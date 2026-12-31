"""Xcode's project files, read and written out for swift-build: swb/pbx.py, swb/syncgroups.py and swb/project.py."""
import contextlib
import io
import json
import os
import sys

from support import ROOT, Case, unittest

sys.path.insert(0, str(ROOT / 'swb'))
import pbx                          # noqa: E402
import project                      # noqa: E402

APP, FRAMEWORK, WATCH = 'com.apple.product-type.application', 'com.apple.product-type.framework', 'com.apple.product-type.application.watchapp2'


def written(value):
    """VALUE as a project file writes it"""
    if isinstance(value, dict):
        return '{%s}' % ''.join('%s = %s;' % (written(key), written(one)) for key, one in value.items())
    if isinstance(value, list):
        return '(%s)' % ''.join(written(one) + ',' for one in value)
    return '"%s"' % str(value).replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')


class ProjectCase(Case):
    def project(self, objects=None, target=None, settings=None, name='App', files=(), groups=None):
        """A project App with one application App. OBJECTS are added to it, TARGET and SETTINGS change the application, GROUPS are the children of its main group."""
        everything = {
            'P': {'isa': 'PBXProject', 'mainGroup': 'G', 'buildConfigurationList': 'PL', 'targets': ['T'], 'knownRegions': ['en']},
            'G': {'isa': 'PBXGroup', 'sourceTree': '<group>', 'children': groups or []},
            'PL': {'isa': 'XCConfigurationList', 'buildConfigurations': ['PC'], 'defaultConfigurationName': 'Debug'},
            'PC': {'isa': 'XCBuildConfiguration', 'name': 'Debug', 'buildSettings': {'SDKROOT': 'iphoneos'}},
            'TL': {'isa': 'XCConfigurationList', 'buildConfigurations': ['TC']},
            'TC': {'isa': 'XCBuildConfiguration', 'name': 'Debug', 'buildSettings': settings or {}},
            'T': {'isa': 'PBXNativeTarget', 'name': 'App', 'productType': APP, 'productReference': 'R', 'buildConfigurationList': 'TL', 'buildPhases': [], **(target or {})},
            'R': {'isa': 'PBXFileReference', 'explicitFileType': 'wrapper.application', 'path': 'App.app', 'sourceTree': 'BUILT_PRODUCTS_DIR'}}
        for key, value in (objects or {}).items():
            everything[key] = {**everything.get(key, {}), **value}
        for one in files:
            self.file(one)
        self.file('%s.xcodeproj/project.pbxproj' % name, '// !$*UTF8*$!\n' + written({'archiveVersion': '1', 'objects': everything, 'rootObject': 'P'}))
        return self.dir / ('%s.xcodeproj' % name)

    def converted(self, *given, **named):
        """(project, {name: target}, what was said) of a project"""
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            one = project.Converter(str(self.project(*given, **named)))
            one.leave_out_other_platforms()
            objects = one.objects(one.tree(), {})
        json.dumps(objects)
        return objects[0]['contents'], {each['contents']['name']: each['contents'] for each in objects[1:]}, said.getvalue()

    def phase(self, one, **more):
        """The one phase ONE of the application, converted"""
        _, targets, said = self.converted({'X': one, **more.pop('objects', {})}, target={'buildPhases': ['X']}, **more)
        self.said_there = said
        return targets['App']['buildPhases'][0]


def names(phase, tree):
    """The paths of a phase's files"""
    found, waiting = {}, [tree]
    while waiting:
        one = waiting.pop()
        found[one['guid']] = one.get('path') or one.get('name')
        waiting += one.get('children', [])
    return sorted(found[file['fileReference']] for file in phase['buildFiles'])


def phases(target):
    return {one['type'].rpartition('.')[2]: one for one in target['buildPhases']}


class Reading(ProjectCase):
    def test_the_old_property_list(self):
        self.assertEqual(pbx.parse('// !$*UTF8*$!\n{ /* a comment */ a = b.c; "d e" = ( 1, "two; }", ); f = {}; g = "say \\"it\\"\\n\\U00e9\\ud83d\\ude00\\101"; }'),
                         {'a': 'b.c', 'd e': ['1', 'two; }'], 'f': {}, 'g': 'say "it"\n\u00e9\U0001f600A'})

    def test_a_broken_escape_is_said(self):
        for text in (r'"\U12"', r'"\u"', r'"\q"'):
            with self.subTest(text), self.assertRaises(pbx.NotAProject):
                pbx.parse('{ a = %s; }' % text)

    def test_a_file_that_is_no_project_is_named(self):
        path = self.project()
        whole = (path / 'project.pbxproj').read_text()
        for text in ('', '<html></html>', whole[:200], '{ archiveVersion = 1; }', whole.replace('"rootObject" = "P"', '"rootObject" = "nobody"')):
            (path / 'project.pbxproj').write_text(text)
            with self.subTest(text[:20]), self.assertRaisesRegex(pbx.NotAProject, 'App.xcodeproj/project.pbxproj is no Xcode project'):
                pbx.Project(str(path))

    def test_where_a_file_lies(self):
        one = pbx.Project(str(self.project({
            'P': {'projectDirPath': 'src'}, 'A': {'isa': 'PBXGroup', 'path': 'App', 'sourceTree': '<group>', 'children': ['B', 'C', 'D']},
            'B': {'isa': 'PBXFileReference', 'path': 'a.swift', 'sourceTree': '<group>'}, 'C': {'isa': 'PBXFileReference', 'path': 'b.swift', 'sourceTree': 'SOURCE_ROOT'},
            'D': {'isa': 'PBXFileReference', 'path': '/tmp/c.swift', 'sourceTree': '<absolute>'}}, groups=['A'])))
        self.assertEqual([one.path_of(name) for name in 'BCD'], [str(self.dir / 'src/App/a.swift'), str(self.dir / 'src/b.swift'), '/tmp/c.swift'])

    def test_a_name_in_another_case(self):
        self.file('Shared/View.swift')
        self.assertEqual(pbx.on_disk(str(self.dir / 'shared/view.swift')), str(self.dir / 'Shared/View.swift'))
        self.assertIsNone(pbx.on_disk(str(self.dir / 'shared/other.swift')))
        self.file('shared/other')
        self.assertIsNone(pbx.on_disk(str(self.dir / 'SHARED/View.swift')), 'two folders could be meant')


class SynchronizedFolders(ProjectCase):
    FOLDER = {'isa': 'PBXFileSystemSynchronizedRootGroup', 'path': 'App', 'sourceTree': '<group>'}

    def folder(self, files, folder=None, target=None, settings=None, **objects):
        for one in files:
            self.file('App/' + one)
        self.tree, targets, self.said_there = self.converted({'S': {**self.FOLDER, **(folder or {})}, **objects}, groups=['S'],
                                                             target={'fileSystemSynchronizedGroups': ['S'], **(target or {})}, settings=settings)
        return targets

    def files(self, target, phase):
        return names(phases(target)[phase], self.tree['groupTree']) if phase in phases(target) else []

    def test_every_file_goes_where_its_kind_belongs(self):
        app = self.folder(['App.swift', 'Views/List.swift', 'old.m', 'old.h', 'data.json', 'Assets.xcassets/Contents.json', 'notes.md', '.hidden', 'App.entitlements'])['App']
        self.assertEqual(self.files(app, 'sources'), ['App.swift', 'List.swift', 'old.m'])
        self.assertEqual(self.files(app, 'resources'), ['Assets.xcassets', 'data.json', 'notes.md'])
        self.assertEqual(app['predominantSourceCodeLanguage'], 'Xcode.SourceCodeLanguage.Swift')

    def test_every_kind_that_is_compiled_is_not_copied(self):
        compiled = ['Marks.d', 'a.C', 'a.CPP', 'a.M', 'a.asm', 'a.c++', 'a.cp', 'a.i', 'a.ii', 'a.mi', 'a.mii', 'a.tcc', 'mach.defs', 'parse.y', 'parse.yy', 'scan.l', 'scan.lpp']
        app = self.folder(['App.swift', *compiled, 'a.H', 'a.hh', 'a.hxx', 'a.ipp', 'App.pch', 'house.dae'])['App']
        self.assertEqual(self.files(app, 'sources'), ['App.swift', *compiled])
        self.assertEqual(self.files(app, 'resources'), ['house.dae'], 'no header is in the app')
        kinds = {one['path']: one['fileType'] for one in self.tree['groupTree']['children'][0]['children']}
        self.assertEqual([kinds[name] for name in ('Marks.d', 'a.C', 'a.CPP', 'a.M', 'scan.l', 'parse.y', 'house.dae')],
                         ['sourcecode.dtrace', 'sourcecode.cpp.cpp', 'sourcecode.cpp.cpp', 'sourcecode.cpp.objcpp', 'sourcecode.lex', 'sourcecode.yacc', 'text.xml.dae'])

    def test_libraries_are_linked_and_found(self):
        app = self.folder(['App.swift', 'More/Kit.framework/Kit', 'libz.a', 'My Libs/liby.dylib', 'My Libs/libx.tbd', 'Big.xcframework/Info.plist'], folder={'exceptions': ['E']},
                          settings={'LIBRARY_SEARCH_PATHS': ['$(inherited)', 'Old']}, E={
            'isa': 'PBXFileSystemSynchronizedBuildFileExceptionSet', 'target': 'T', 'attributesByRelativePath': {'More/Kit.framework': ['Weak']}})['App']
        self.assertEqual(self.files(app, 'frameworks'), ['Big.xcframework', 'Kit.framework', 'libx.tbd', 'liby.dylib', 'libz.a'])
        self.assertEqual([one.get('shouldLinkWeakly') for one in phases(app)['frameworks']['buildFiles']].count('true'), 1)
        self.assertEqual(self.files(app, 'resources'), [])
        settings = app['buildConfigurations'][0]['buildSettings']
        self.assertEqual(settings['FRAMEWORK_SEARCH_PATHS'], '$(inherited) $(PROJECT_DIR)/App/More')
        self.assertEqual(settings['LIBRARY_SEARCH_PATHS'], '$(inherited) Old "$(PROJECT_DIR)/App/My Libs" $(PROJECT_DIR)/App')

    def test_exceptions(self):
        app = self.folder(['App.swift', 'Not.swift', 'fast.m'], folder={'exceptions': ['E']}, E={
            'isa': 'PBXFileSystemSynchronizedBuildFileExceptionSet', 'target': 'T', 'membershipExceptions': ['Not.swift'],
            'additionalCompilerFlagsByRelativePath': {'fast.m': '-O3 -DFAST=1'}, 'platformFiltersByRelativePath': {'App.swift': ['ios', 'ios-maccatalyst']}})['App']
        self.assertEqual(self.files(app, 'sources'), ['App.swift', 'fast.m'])
        swift, objc = phases(app)['sources']['buildFiles']
        self.assertEqual(swift['platformFilters'], [{'platform': 'ios', 'environment': ''}, {'platform': 'ios', 'environment': 'maccatalyst'}])
        self.assertEqual(objc['additionalCompilerOptions'], '-O3 -DFAST=1')
        self.assertNotIn('platformFilters', objc)

    def test_a_filter_of_a_folder_holds_for_what_is_in_it(self):
        app = self.folder(['App.swift', 'Mac/Window.swift'], folder={'exceptions': ['E']}, E={
            'isa': 'PBXFileSystemSynchronizedBuildFileExceptionSet', 'target': 'T', 'platformFiltersByRelativePath': {'Mac': ['macos']}})['App']
        self.assertEqual([one.get('platformFilters') for one in phases(app)['sources']['buildFiles']], [None, [{'platform': 'macos', 'environment': ''}]])

    def test_a_file_that_belongs_to_another_target(self):
        targets = self.folder(['App.swift', 'Shared.swift'], folder={'exceptions': ['E']},
                              P={'targets': ['T', 'T2']}, T2={'isa': 'PBXNativeTarget', 'name': 'Kit', 'productType': FRAMEWORK, 'buildConfigurationList': 'TL', 'buildPhases': []},
                              E={'isa': 'PBXFileSystemSynchronizedBuildFileExceptionSet', 'target': 'T2', 'membershipExceptions': ['Shared.swift']})
        self.assertEqual(self.files(targets['App'], 'sources'), ['App.swift', 'Shared.swift'])
        self.assertEqual(self.files(targets['Kit'], 'sources'), ['Shared.swift'])

    def test_a_file_for_one_named_phase(self):
        app = self.folder(['App.swift', 'tool.js'], folder={'exceptions': ['E']}, target={'buildPhases': ['C']},
                          C={'isa': 'PBXCopyFilesBuildPhase', 'dstSubfolderSpec': '7', 'dstPath': 'web'},
                          E={'isa': 'PBXFileSystemSynchronizedGroupBuildPhaseMembershipExceptionSet', 'buildPhase': 'C', 'membershipExceptions': ['tool.js'],
                             'attributesByRelativePath': {'tool.js': ['CodeSignOnCopy', 'RemoveHeadersOnCopy']}, 'platformFiltersByRelativePath': {'tool.js': ['ios']}})['App']
        self.assertEqual(self.files(app, 'copy-files'), ['tool.js'])
        self.assertEqual([{key: value for key, value in one.items() if key not in ('guid', 'fileReference')} for one in phases(app)['copy-files']['buildFiles']],
                         [{'codeSignOnCopy': 'true', 'removeHeadersOnCopy': 'true', 'platformFilters': [{'platform': 'ios', 'environment': ''}]}])
        self.assertEqual(self.files(app, 'resources'), ['tool.js'], 'it stays where it was')
        self.assertNotIn('codeSignOnCopy', phases(app)['resources']['buildFiles'][0])

    def into(self, phase, files, listed, left_out=(), **folder):
        """The application with FILES, of which LISTED are assigned to PHASE and LEFT_OUT are taken out of the target"""
        return self.folder(files, folder={'exceptions': ['E', 'F'], **folder}, target={'buildPhases': ['C']}, C=phase,
                           E={'isa': 'PBXFileSystemSynchronizedBuildFileExceptionSet', 'target': 'T', 'membershipExceptions': list(left_out)},
                           F={'isa': 'PBXFileSystemSynchronizedGroupBuildPhaseMembershipExceptionSet', 'buildPhase': 'C', 'membershipExceptions': listed})['App']

    def test_a_file_for_one_phase_only_stands_in_both_lists(self):
        copy = {'isa': 'PBXCopyFilesBuildPhase', 'dstSubfolderSpec': '7', 'dstPath': 'web'}
        app = self.into(copy, ['App.swift', 'tool.js'], ['tool.js'], ['tool.js'])
        self.assertEqual((self.files(app, 'copy-files'), self.files(app, 'resources')), (['tool.js'], []))

    def test_a_source_that_is_also_in_another_phase_is_compiled(self):
        app = self.into({'isa': 'PBXHeadersBuildPhase'}, ['App.swift', 'Bar.m'], ['Bar.m'])
        self.assertEqual((self.files(app, 'sources'), self.files(app, 'headers')), (['App.swift', 'Bar.m'], ['Bar.m']))

    def test_a_storyboard_that_is_assigned_to_the_resources(self):
        app = self.into({'isa': 'PBXResourcesBuildPhase'}, ['App.swift', 'Base.lproj/Main.storyboard', 'de.lproj/Main.strings'], ['Base.lproj/Main.storyboard'], ['/Localized/Main.storyboard'])
        self.assertEqual(self.files(app, 'resources'), ['Main.storyboard'])

    def test_a_file_is_once_in_a_phase(self):
        app = self.into({'isa': 'PBXSourcesBuildPhase'}, ['App.swift', 'Price.mlmodel'], ['Price.mlmodel'])
        self.assertEqual(self.files(app, 'sources'), ['App.swift', 'Price.mlmodel'])
        self.assertEqual(len({one['guid'] for one in phases(app)['sources']['buildFiles']}), 2)
        app = self.into({'isa': 'PBXSourcesBuildPhase'}, ['App.swift', 'Price.mlmodel'], ['Price.mlmodel'], ['Price.mlmodel'])
        self.assertEqual([one.get('intentsCodegenVisibility') for one in phases(app)['sources']['buildFiles']], [None, 'project'], 'its classes are made there too')

    def test_a_list_can_name_a_folder(self):
        copy = {'isa': 'PBXCopyFilesBuildPhase', 'dstSubfolderSpec': '7', 'dstPath': 'web'}
        app = self.into(copy, ['App.swift', 'web/a.js', 'web/b/c.js', 'website.js'], ['web'], ['web'])
        self.assertEqual((self.files(app, 'copy-files'), self.files(app, 'resources')), (['a.js', 'c.js'], ['website.js']))
        app = self.into(copy, ['App.swift'], ['web'], ['web'], explicitFolders=['web'])
        self.assertEqual((self.files(app, 'copy-files'), self.files(app, 'resources')), (['web'], ['website.js']))

    def test_a_framework_that_is_embedded_is_linked_too(self):
        app = self.into({'isa': 'PBXCopyFilesBuildPhase', 'dstSubfolderSpec': '10'}, ['App.swift', 'Libs/Kit.framework/Kit'], ['Libs/Kit.framework'])
        self.assertEqual((self.files(app, 'copy-files'), self.files(app, 'frameworks')), (['Kit.framework'], ['Kit.framework']))

    def test_the_targets_own_information_list_is_not_copied(self):
        for said in ('App/Info.plist', './App/Info.plist'):
            app = self.folder(['App.swift', 'Info.plist', 'More/Info.plist'], settings={'INFOPLIST_FILE': said})['App']
            self.assertEqual(names(phases(app)['resources'], self.tree['groupTree']), ['Info.plist'], 'the other one is a plain resource')

    def test_it_can_be_named_in_an_xcconfig_file_or_by_the_projects_folder(self):
        self.file('Base.xcconfig', '#include "More.xcconfig"\n')
        base = {'C': {'isa': 'PBXFileReference', 'path': 'Base.xcconfig', 'sourceTree': '<group>'}, 'TC': {'baseConfigurationReference': 'C'}}
        for said, left in (('App/Info.plist', []), ('"$(SRCROOT)/App/Info.plist"', []), ('${PROJECT_DIR}/App/info.plist', []), ('$(inherited)', ['Info.plist']), ('$(OTHER)/Info.plist', ['Info.plist'])):
            self.file('More.xcconfig', 'INFOPLIST_FILE = %s\n' % said)
            app = self.folder(['App.swift', 'Info.plist'], **base)['App']
            self.assertEqual(self.files(app, 'resources'), left, said)

    def test_languages_are_one_file_with_variants(self):
        app = self.folder(['App.swift', 'en.lproj/Info.strings', 'de.lproj/Info.strings', 'Base.lproj/Main.storyboard', 'de.lproj/Main.strings'])['App']
        self.assertEqual(self.files(app, 'resources'), ['Info.strings', 'Main.storyboard'])
        groups = {one['name']: one for one in self.tree['groupTree']['children'][0]['children'] if one['type'] == 'variantGroup'}
        self.assertEqual([(one['regionVariantName'], one['path']) for one in groups['Main.storyboard']['children']], [('Base', 'Base.lproj/Main.storyboard'), ('de', 'de.lproj/Main.strings')])
        self.assertEqual([one['fileType'] for one in groups['Main.storyboard']['children']], ['file.storyboard', 'text.plist.strings'])

    def test_a_folder_that_is_one_piece(self):
        app = self.folder(['App.swift', 'Guide.help/index.html', 'Look.icon/icon.json', 'Model.xcdatamodeld/M.xcdatamodel/contents', 'web/index.html', 'en.lproj/Guide.help/index.html'],
                          folder={'explicitFolders': ['web']})['App']
        self.assertEqual(self.files(app, 'sources'), ['App.swift', 'Model.xcdatamodeld'])
        self.assertEqual(self.files(app, 'resources'), ['Guide.help', 'Guide.help', 'Look.icon', 'web'])

    def test_models_and_intent_definitions_are_compiled_and_have_classes(self):
        app = self.folder(['App.swift', 'Price.mlmodel', 'Base.lproj/Tea.intentdefinition', 'de.lproj/Tea.strings'])['App']
        self.assertEqual(self.files(app, 'sources'), ['App.swift', 'Price.mlmodel', 'Tea.intentdefinition'])
        self.assertEqual(sorted(str(one.get('intentsCodegenVisibility')) for one in phases(app)['sources']['buildFiles']), ['None', 'project', 'public'])

    def test_a_link_that_leads_back(self):
        self.file('App/App.swift')
        (self.dir / 'App/again').symlink_to(self.dir / 'App')
        app = self.folder([])['App']
        self.assertEqual(self.files(app, 'sources'), ['App.swift'])
        self.assertIn('leads back', self.said_there)

    def test_headers_of_a_framework(self):
        kit = self.folder(['Kit.h', 'Inner.h', 'Kit.m'], folder={'exceptions': ['E']}, target={'productType': FRAMEWORK}, E={
            'isa': 'PBXFileSystemSynchronizedBuildFileExceptionSet', 'target': 'T', 'publicHeaders': ['Kit.h']})['App']
        self.assertEqual([one.get('headerVisibility') for one in phases(kit)['headers']['buildFiles']], [None, 'public'])


class FilesAndGroups(ProjectCase):
    def test_a_file_that_no_group_has(self):
        tree, targets, _ = self.converted({'X': {'isa': 'PBXSourcesBuildPhase', 'files': ['B']}, 'B': {'isa': 'PBXBuildFile', 'fileRef': 'F'},
                                           'F': {'isa': 'PBXFileReference', 'path': 'lost.swift', 'sourceTree': '<group>'}}, target={'buildPhases': ['X']})
        self.assertEqual(names(targets['App']['buildPhases'][0], tree['groupTree']), ['lost.swift'])
        self.assertEqual(tree['groupTree']['children'][0]['sourceTree'], 'SOURCE_ROOT')

    def test_what_the_project_names_and_does_not_have(self):
        phase = self.phase({'isa': 'PBXSourcesBuildPhase', 'files': ['nobody', 'B', 'C']}, objects={'B': {'isa': 'PBXBuildFile', 'fileRef': 'gone'}, 'C': {'isa': 'PBXBuildFile'}})
        self.assertEqual(phase['buildFiles'], [])

    def test_a_file_whose_name_has_another_case_on_the_disk(self):
        tree, _, said = self.converted({'A': {'isa': 'PBXGroup', 'path': 'shared', 'sourceTree': '<group>', 'children': ['F', 'U']},
                                        'F': {'isa': 'PBXFileReference', 'path': 'view.swift', 'sourceTree': '<group>'},
                                        'U': {'isa': 'PBXFileReference', 'path': '../other/B.swift', 'sourceTree': '<group>'}}, groups=['A'], files=['Shared/View.swift', 'Other/b.swift'])
        group = tree['groupTree']['children'][0]
        self.assertEqual([group['path'], *(one['path'] for one in group['children'])], ['Shared', 'View.swift', '../Other/b.swift'])
        self.assertIn('a Mac does not tell them apart', said)

    def test_a_file_whose_accent_is_written_in_the_other_form(self):
        for asked, there in (('Cafe\u0301.txt', 'Caf\u00e9.txt'), ('caf\u00e9.md', 'Cafe\u0301.md')):
            tree, _, said = self.converted({'F': {'isa': 'PBXFileReference', 'path': asked, 'sourceTree': '<group>'}}, groups=['F'], files=[there])
            self.assertEqual([one['path'] for one in tree['groupTree']['children']], [there])
            self.assertIn('a Mac does not tell them apart', said)

    def test_languages_and_versions(self):
        tree, _, _ = self.converted({'V': {'isa': 'PBXVariantGroup', 'name': 'L.strings', 'sourceTree': '<group>', 'children': ['F']},
                                     'F': {'isa': 'PBXFileReference', 'name': 'de', 'path': 'de.lproj/L.strings', 'sourceTree': '<group>'},
                                     'M': {'isa': 'XCVersionGroup', 'path': 'M.xcdatamodeld', 'sourceTree': '<group>', 'versionGroupType': 'wrapper.xcdatamodel', 'children': []}}, groups=['V', 'M'])
        languages, versions = tree['groupTree']['children']
        self.assertEqual((languages['type'], languages['children'][0]['regionVariantName']), ('variantGroup', 'de'))
        self.assertEqual((versions['type'], versions['fileType']), ('versionGroup', 'wrapper.xcdatamodeld'))

    def test_what_is_said_of_a_file_in_a_phase(self):
        phase = self.phase({'isa': 'PBXFrameworksBuildPhase', 'files': ['B']}, objects={
            'F': {'isa': 'PBXFileReference', 'path': 'a.framework', 'sourceTree': '<group>'},
            'B': {'isa': 'PBXBuildFile', 'fileRef': 'F', 'platformFilter': 'ios', 'settings': {'ATTRIBUTES': ['Weak', 'CodeSignOnCopy', 'RemoveHeadersOnCopy'], 'COMPILER_FLAGS': '-w'}}}, groups=['F'])
        self.assertEqual(phase['buildFiles'], [{'guid': 'B', 'fileReference': 'F', 'platformFilters': [{'platform': 'ios', 'environment': ''}], 'codeSignOnCopy': 'true',
                                                'removeHeadersOnCopy': 'true', 'shouldLinkWeakly': 'true', 'additionalCompilerOptions': '-w'}])

    def test_who_gets_the_classes_of_a_model_and_of_an_intent_definition(self):
        """The engine makes no classes unless the file in its phase says for whom."""
        for path, attributes, whom in (('A.mlmodel', [], 'project'), ('A.mlpackage', ['Public'], 'public'), ('A.mlmodel', ['Private'], 'private'), ('A.intentdefinition', [], 'public'),
                                       ('A.intentdefinition', ['no_codegen'], 'no_codegen'), ('A.intentdefinition', ['project_codegen'], 'project'), ('A.swift', [], None)):
            for languages in ((False, True) if path == 'A.intentdefinition' else (False,)):
                with self.subTest(path, attributes=attributes, languages=languages):
                    file = {'isa': 'PBXFileReference', 'path': path, 'sourceTree': '<group>'}
                    phase = self.phase({'isa': 'PBXSourcesBuildPhase', 'files': ['B']}, groups=['V'], objects={
                        'B': {'isa': 'PBXBuildFile', 'fileRef': 'V', 'settings': {'ATTRIBUTES': attributes}},
                        **({'V': {'isa': 'PBXVariantGroup', 'name': path, 'sourceTree': '<group>', 'children': ['F']}, 'F': {**file, 'name': 'Base', 'path': 'Base.lproj/' + path}} if languages else {'V': file})})
                    self.assertEqual(phase['buildFiles'][0].get('intentsCodegenVisibility'), whom)


class Settings(ProjectCase):
    def settings(self, given, **named):
        _, targets, self.said_there = self.converted(settings=given, **named)
        return targets['App']['buildConfigurations'][0]['buildSettings']

    def test_a_list_is_joined_as_xcode_joins_it(self):
        self.assertEqual(self.settings({'OTHER_SWIFT_FLAGS': ['$(inherited)', '-Xcc -fmodule-map-file=X', '"$(SRCROOT)/My Dir"']}),
                         {'OTHER_SWIFT_FLAGS': '$(inherited) -Xcc -fmodule-map-file=X "$(SRCROOT)/My Dir"'})

    def test_paths_are_called_as_on_the_disk(self):
        made = self.settings({'INFOPLIST_FILE': 'app/info.plist', 'CODE_SIGN_ENTITLEMENTS': '$(SRCROOT)/app/a.entitlements', 'DEVELOPMENT_ASSET_PATHS': '"app/preview content"', 'NAME': 'app/info.plist'},
                             files=['App/Info.plist', 'App/Preview Content/a.json'])
        self.assertEqual(made, {'INFOPLIST_FILE': 'App/Info.plist', 'CODE_SIGN_ENTITLEMENTS': '$(SRCROOT)/app/a.entitlements', 'DEVELOPMENT_ASSET_PATHS': '"App/Preview Content"', 'NAME': 'app/info.plist'})

    def test_the_sdk_is_the_simulators(self):
        self.assertEqual(self.settings({'SDKROOT': 'iphoneos', 'SDKROOT[sdk=macosx*]': 'macosx'})['SDKROOT'], 'iphonesimulator')

    def test_a_product_that_was_renamed(self):
        self.file('Names.xcconfig', '// names\n#include "More.xcconfig"\nPRODUCT_NAME = $(TARGET_NAME) ${KIND}; // the name\n')
        self.file('More.xcconfig', 'KIND = Beta\n')
        _, targets, _ = self.converted({'N': {'isa': 'PBXFileReference', 'path': 'Names.xcconfig', 'sourceTree': '<group>'}, 'TC': {'baseConfigurationReference': 'N'}}, groups=['N'])
        self.assertEqual(targets['App']['productReference']['name'], 'App Beta.app')
        self.assertEqual(self.converted(settings={'PRODUCT_NAME': 'New'})[1]['App']['productReference']['name'], 'New.app')
        for unknown in ('$(NOBODY)', 'a/b', '$(inherited)'):
            self.assertEqual(self.converted(settings={'PRODUCT_NAME': unknown})[1]['App']['productReference']['name'], 'App.app')


    def test_a_settings_file_in_a_group_that_no_other_group_holds(self):
        """as XcodeGen writes them"""
        objects = {'PC': {'baseConfigurationReference': 'S'}, 'S': {'isa': 'PBXFileReference', 'path': 'Base.xcconfig', 'sourceTree': '<group>', 'lastKnownFileType': 'text.xcconfig'},
                   'L': {'isa': 'PBXGroup', 'sourceTree': '<group>', 'path': 'Config', 'children': ['S']}}
        self.file('Config/Base.xcconfig', 'A = 1\n')
        made, _, said = self.converted(objects)
        found = [one for one in made['groupTree']['children'] if one.get('path', '').endswith('.xcconfig')]
        self.assertEqual([(one['path'], one['sourceTree']) for one in found], [('Config/Base.xcconfig', 'SOURCE_ROOT')])
        self.assertEqual(made['buildConfigurations'][0]['baseConfigurationFileReference'], found[0]['guid'])
        self.assertNotIn('settings file', said)
        (self.dir / 'Config/Base.xcconfig').unlink()
        self.assertRegex(self.converted(objects)[2], r'the settings file \S+/Config/Base.xcconfig is not there')
        self.file('Base.xcconfig', 'A = 1\n')                                              # the group stands for the project's own folder
        made, _, said = self.converted(objects)
        self.assertEqual([one['path'] for one in made['groupTree']['children'] if one.get('path', '').endswith('.xcconfig')], ['Base.xcconfig'])
        self.assertNotIn('settings file', said)
        whole = self.converted({**objects, 'G': {'children': ['L']}})[0]                    # a group holds it: once
        self.assertEqual(json.dumps(whole['groupTree']).count('Base.xcconfig'), 1)

    def test_an_older_ios_than_the_projects(self):
        """flb build --ios"""
        def made_for(ios, project=None, target=None):
            one = project_of = globals()['project'].Converter(str(self.project({'PC': {'buildSettings': {'SDKROOT': 'iphoneos', **({'IPHONEOS_DEPLOYMENT_TARGET': project} if project else {})}}},
                                                                               settings={'IPHONEOS_DEPLOYMENT_TARGET': target} if target else {})))
            one.leave_out_other_platforms()
            one.ios = ios
            objects = project_of.objects(one.tree(), {})
            return [each['contents']['buildConfigurations'][0]['buildSettings'].get('IPHONEOS_DEPLOYMENT_TARGET') for each in objects]
        self.assertEqual(made_for(None, '27.0', '27.0'), ['27.0', '27.0'])
        self.assertEqual(made_for('26.5', '27.0', '27.0'), ['26.5', '26.5'])
        self.assertEqual(made_for('26.5', '17.0', '27.0'), ['17.0', '26.5'])
        self.assertEqual(made_for('26.5', '17.0', '18.0'), ['17.0', '18.0'])
        self.assertEqual(made_for('26.5')[1], '26.5', 'a project that names none is made for the newest iOS')
        self.file('Base.xcconfig', 'IPHONEOS_DEPLOYMENT_TARGET = 27.0\n')                  # said in a file, which the engine reads by itself
        self.project({'TC': {'baseConfigurationReference': 'S'}, 'S': {'isa': 'PBXFileReference', 'path': 'Base.xcconfig', 'sourceTree': '<group>'}, 'G': {'children': ['S']}})
        one = project.Converter(str(self.dir / 'App.xcodeproj'))
        one.leave_out_other_platforms()
        one.ios = '26.5'
        self.assertEqual(one.objects(one.tree(), {})[1]['contents']['buildConfigurations'][0]['buildSettings'].get('IPHONEOS_DEPLOYMENT_TARGET'), '26.5')
        for ios, wanted in (None, None), ('26.5', '26.5'):                                  # one target alone, for the scripts of a scheme
            objects, _ = project.alone(str(self.dir / 'App.xcodeproj'), None, 'App', ios)
            self.assertEqual(objects[-1]['contents']['buildConfigurations'][0]['buildSettings'].get('IPHONEOS_DEPLOYMENT_TARGET'), wanted)
        with unittest.mock.patch.object(project.packages, 'resolve', return_value=([], {})), unittest.mock.patch.object(project.packages, 'for_ios', return_value=[]) as older:
            for ios, asked in (None, []), ('26.5', [([], '26.5')]):
                project.convert(str(self.dir / 'App.xcodeproj'), str(self.dir / 'packages'), '/sdk', '/devroot', ios=ios)
                self.assertEqual([one.args for one in older.call_args_list], asked)


class Phases(ProjectCase):
    def test_where_a_copy_phase_copies_to(self):
        for said, place in (({'dstSubfolderSpec': '10'}, '$(FRAMEWORKS_FOLDER_PATH)'), ({'dstSubfolder': 'Frameworks'}, '$(FRAMEWORKS_FOLDER_PATH)'),
                            ({'dstSubfolder': 'PlugIns'}, '$(PLUGINS_FOLDER_PATH)'), ({'dstSubfolderSpec': '16'}, '<builtProductsDir>'), ({'dstSubfolderSpec': '0'}, '<absolute>')):
            with self.subTest(said):
                self.assertEqual(self.phase({'isa': 'PBXCopyFilesBuildPhase', 'dstPath': 'x', **said})['destinationSubfolder'], place)
        with self.assertRaisesRegex(ValueError, 'Elsewhere'):
            self.phase({'isa': 'PBXCopyFilesBuildPhase', 'dstSubfolder': 'Elsewhere'})

    def test_a_script(self):
        phase = self.phase({'isa': 'PBXShellScriptBuildPhase', 'name': 'Say', 'shellPath': '/bin/sh', 'shellScript': ['set -eu', "printf '%s' value", ''], 'inputPaths': ['$(SRCROOT)/a'],
                            'outputPaths': ['$(DERIVED_FILE_DIR)/b'], 'alwaysOutOfDate': '1', 'dependencyFile': '$(DERIVED_FILE_DIR)/c.d'})
        self.assertEqual(phase['scriptContents'], "set -eu\nprintf '%s' value\n")
        self.assertTrue(phase['shellPath'].endswith('swb/bin/mac-sh'))
        self.assertEqual((phase['inputFilePaths'], phase['outputFilePaths'], phase['alwaysOutOfDate'], phase['dependencyFilePaths']),
                         (['$(SRCROOT)/a'], ['$(DERIVED_FILE_DIR)/b'], 'true', ['$(DERIVED_FILE_DIR)/c.d']))

    def test_the_macs_own_programs_are_the_kits(self):
        given = '#!/usr/libexec/PlistBuddy\n/usr/libexec/PlistBuddy -c "Print" a.plist\n[ -x /usr/libexec/PlistBuddy ] && echo /usr/libexec/PlistBuddy.txt\n'
        found = self.phase({'isa': 'PBXShellScriptBuildPhase', 'shellScript': given})['scriptContents']
        if os.path.exists('/usr/libexec/PlistBuddy'):
            self.assertEqual(found, given)
        else:
            self.assertEqual(found, given.replace('\n/usr/libexec/PlistBuddy -c', '\nPlistBuddy -c'))

    def test_a_script_file_whose_name_has_another_case(self):
        self.file('Tools/make.py')
        for given, found in (('python3 tools/make.py "an argument"\n', 'python3 Tools/make.py "an argument"\n'), ('bash ./tools/make.py', 'bash ./Tools/make.py'),
                             ('cd x; python3 tools/make.py', None), ('echo tools/make.py', None), ('python3 tools/none.py', None), ('python3 "$MAKE"', None)):
            with self.subTest(given):
                self.assertEqual(self.phase({'isa': 'PBXShellScriptBuildPhase', 'shellScript': given})['scriptContents'], found or given)

    def test_what_nobody_knows_is_said(self):
        for one in ({'isa': 'PBXRezBuildPhase'}, {'isa': 'PBXShellScriptBuildPhase', 'shellScript': ['a', {}]}):
            with self.subTest(one), self.assertRaises(ValueError):
                self.phase(one)

    def test_rules(self):
        _, targets, _ = self.converted({'U': {'isa': 'PBXBuildRule', 'fileType': 'pattern.proxy', 'filePatterns': '*.txt', 'compilerSpec': 'com.apple.compilers.proxy.script', 'script': 'cp a b',
                                              'outputFiles': ['$(DERIVED_FILE_DIR)/b'], 'outputFilesCompilerFlags': ['-w -O0']}}, target={'buildRules': ['U']})
        rule = targets['App']['buildRules'][0]
        self.assertEqual((rule['filePatterns'], rule['scriptContents'], rule['outputFilesCompilerFlags']), ('*.txt', 'cp a b', [['-w', '-O0']]))


class Targets(ProjectCase):
    def test_a_target_for_another_platform_is_left_out(self):
        _, targets, said = self.converted({
            'P': {'targets': ['T', 'W']}, 'W': {'isa': 'PBXNativeTarget', 'name': 'Watch', 'productType': WATCH, 'productReference': 'WR', 'buildConfigurationList': 'WL', 'buildPhases': []},
            'WL': {'isa': 'XCConfigurationList', 'buildConfigurations': ['WC']}, 'WC': {'isa': 'XCBuildConfiguration', 'name': 'Debug', 'buildSettings': {'SDKROOT': 'watchos'}},
            'WR': {'isa': 'PBXFileReference', 'path': 'Watch.app', 'sourceTree': 'BUILT_PRODUCTS_DIR'}, 'D': {'isa': 'PBXTargetDependency', 'target': 'W', 'targetProxy': 'Y'}, 'Y': {'isa': 'PBXContainerItemProxy'},
            'X': {'isa': 'PBXCopyFilesBuildPhase', 'dstSubfolderSpec': '16', 'files': ['B']}, 'B': {'isa': 'PBXBuildFile', 'fileRef': 'WR'}},
            target={'dependencies': ['D'], 'buildPhases': ['X']})
        self.assertEqual(list(targets), ['App'])
        self.assertEqual((targets['App']['dependencies'], targets['App']['buildPhases'][0]['buildFiles']), ([], []))
        self.assertIn('App is built without Watch', said)

    def test_a_target_for_ios_and_the_mac_stays(self):
        _, targets, _ = self.converted(settings={'SDKROOT': 'auto', 'SUPPORTED_PLATFORMS': 'macosx iphoneos iphonesimulator'})
        self.assertEqual(list(targets), ['App'])

    def test_a_target_of_another_project(self):
        inner = self.dir / 'Lib'
        inner.mkdir()
        outer, self.dir = self.dir, inner
        self.project({'T': {'name': 'Lib', 'productType': FRAMEWORK, 'productReference': 'LR'}, 'LR': {'isa': 'PBXFileReference', 'path': 'Lib.framework', 'sourceTree': 'BUILT_PRODUCTS_DIR'}}, name='Lib')
        # identifiers are one space for swift-build, so the inner target has its own here
        text = (inner / 'Lib.xcodeproj/project.pbxproj').read_text()
        (inner / 'Lib.xcodeproj/project.pbxproj').write_text(text.replace('"T"', '"LT"'))
        self.dir = outer
        _, targets, _ = self.converted({
            'P': {'projectReferences': [{'ProductGroup': 'Q', 'ProjectRef': 'O'}]}, 'Q': {'isa': 'PBXGroup', 'children': ['Z'], 'sourceTree': '<group>'},
            'O': {'isa': 'PBXFileReference', 'path': 'Lib/Lib.xcodeproj', 'sourceTree': '<group>'}, 'Z': {'isa': 'PBXReferenceProxy', 'remoteRef': 'Y', 'path': 'Lib.framework'},
            'Y': {'isa': 'PBXContainerItemProxy', 'containerPortal': 'O', 'proxyType': '2', 'remoteGlobalIDString': 'LR'},
            'V': {'isa': 'PBXContainerItemProxy', 'containerPortal': 'O', 'proxyType': '1', 'remoteGlobalIDString': 'LT', 'remoteInfo': 'Lib'}, 'D': {'isa': 'PBXTargetDependency', 'name': 'Lib', 'targetProxy': 'V'},
            'X': {'isa': 'PBXFrameworksBuildPhase', 'files': ['B']}, 'B': {'isa': 'PBXBuildFile', 'fileRef': 'Z'}}, groups=['O'], target={'buildPhases': ['X'], 'dependencies': ['D']})
        self.assertEqual(targets['App']['buildPhases'][0]['buildFiles'], [{'guid': 'B', 'targetReference': 'LT'}])
        self.assertEqual(targets['App']['dependencies'], [{'guid': 'LT', 'name': 'Lib'}])

    def test_packages(self):
        with contextlib.redirect_stderr(io.StringIO()) as said:
            one = project.Converter(str(self.project({
                'X': {'isa': 'PBXFrameworksBuildPhase', 'files': ['B', 'B2']}, 'B': {'isa': 'PBXBuildFile', 'productRef': 'U'}, 'B2': {'isa': 'PBXBuildFile', 'productRef': 'U2'},
                'U': {'isa': 'XCSwiftPackageProductDependency', 'productName': 'Tools'}, 'U2': {'isa': 'XCSwiftPackageProductDependency', 'productName': 'Nobody'}},
                target={'buildPhases': ['X'], 'packageProductDependencies': ['U', 'U2']})))
            app = one.objects(one.tree(), {'Tools': 'PACKAGE-Tools'})[1]['contents']
        self.assertEqual(app['dependencies'], [{'guid': 'PACKAGE-Tools', 'name': 'Tools'}])
        self.assertEqual(app['buildPhases'][0]['buildFiles'], [{'guid': 'B', 'targetReference': 'PACKAGE-Tools'}])
        self.assertIn('uses the package product Nobody, which no package has', said.getvalue())

    def test_an_aggregate_and_a_legacy_target(self):
        _, targets, _ = self.converted({'P': {'targets': ['T', 'A', 'L']}, 'A': {'isa': 'PBXAggregateTarget', 'name': 'All', 'buildConfigurationList': 'TL', 'buildPhases': []},
                                        'L': {'isa': 'PBXLegacyTarget', 'name': 'Make', 'buildConfigurationList': 'TL', 'buildToolPath': '/usr/bin/make', 'buildArgumentsString': 'all'}})
        self.assertEqual([(name, one['type']) for name, one in targets.items()], [('App', 'standard'), ('All', 'aggregate'), ('Make', 'external')])
        self.assertEqual((targets['Make']['toolPath'], targets['Make']['arguments']), ('/usr/bin/make', 'all'))

    def test_the_applications_of_a_project(self):
        path = self.project({'P': {'targets': ['T', 'K']}, 'K': {'isa': 'PBXNativeTarget', 'name': 'Kit', 'productType': FRAMEWORK, 'buildConfigurationList': 'TL'}})
        self.assertEqual(project.applications(str(path)), ['App'])

    def test_what_is_known_before_the_build(self):
        path = self.project({'P': {'targets': ['T']}, 'PC': {'buildSettings': {'SDKROOT': 'iphoneos', 'IPHONEOS_DEPLOYMENT_TARGET': '17.0'}}, 'PL': {'buildConfigurations': ['PC', 'PB']},
                             'PB': {'isa': 'XCBuildConfiguration', 'name': 'Beta', 'buildSettings': {'SDKROOT': 'iphoneos', 'IPHONEOS_DEPLOYMENT_TARGET': '27.0'}}, 'TL': {'buildConfigurations': ['TC', 'TB', 'TD']},
                             'TB': {'isa': 'XCBuildConfiguration', 'name': 'Beta', 'buildSettings': {}}, 'TD': {'isa': 'XCBuildConfiguration', 'name': 'Odd', 'buildSettings': {'IPHONEOS_DEPLOYMENT_TARGET': '$(OLDEST)'}}})
        self.assertEqual(project.about(str(path), 'App'), ({'Debug': '17.0', 'Beta': '27.0', 'Odd': None}, []))
        scheme = '<Scheme><LaunchAction buildConfiguration="%s"><BuildableProductRunnable><BuildableReference BlueprintName="%s"/></BuildableProductRunnable></LaunchAction></Scheme>'
        for name, words in (('a', ('Beta', 'App')), ('b', ('Debug', 'Widget')), ('c', ('Gone', 'App')), ('d', ('Beta', 'App'))):
            self.file(path / 'xcshareddata/xcschemes' / (name + '.xcscheme'), scheme % words)
        self.file(path / 'xcshareddata/xcschemes/e.xcscheme', '<Scheme>')
        self.assertEqual(project.about(str(path), 'App')[1], ['Beta'])
        self.assertEqual(project.about(str(path), 'Other'), ({}, []))

    def test_an_ios_that_stands_under_another_name(self):
        path = self.project({'P': {'targets': ['T']}, 'PC': {'buildSettings': {'SDKROOT': 'iphoneos', 'OURS': '${NEWEST}', 'NEWEST': '27.0', 'ROUND': '$(ROUND)'}}}, settings={'IPHONEOS_DEPLOYMENT_TARGET': '$(OURS)'})
        self.assertEqual(project.about(str(path), 'App')[0], {'Debug': '27.0'})
        one = project.Converter(str(path))
        one.ios = '26.5'
        self.assertEqual(one.configurations(one.o['T'], 'T')[0]['buildSettings']['IPHONEOS_DEPLOYMENT_TARGET'], '26.5')
        path = self.project({'P': {'targets': ['T']}, 'PC': {'buildSettings': {'SDKROOT': 'iphoneos', 'ROUND': '$(ROUND)'}}}, settings={'IPHONEOS_DEPLOYMENT_TARGET': '$(ROUND)'})
        self.assertEqual(project.about(str(path), 'App')[0], {'Debug': None})

    def test_a_project_that_names_no_ios(self):
        for settings, wanted in (({}, ''), ({'IPHONEOS_DEPLOYMENT_TARGET[sdk=iphoneos*]': '17.0'}, None)):
            path = self.project({'P': {'targets': ['T']}, 'PC': {'buildSettings': {'SDKROOT': 'iphoneos'}}}, settings=settings)
            self.assertEqual(project.about(str(path), 'App')[0], {'Debug': wanted})
        path = self.project({'P': {'targets': ['T']}, 'PC': {'buildSettings': {'SDKROOT': 'iphoneos'}}, 'TC': {'baseConfigurationReference': 'S'}, 'S': {'isa': 'PBXFileReference', 'path': 'Gone.xcconfig', 'sourceTree': '<group>'}})
        self.assertEqual(project.about(str(path), 'App')[0], {'Debug': None}, 'the file that cannot be read may name one')

    def test_the_tests_of_its_packages(self):
        manifest = 'let package = Package(name: "%s", targets: [.target(name: "%s"), .testTarget(\n  name: "%sTests", dependencies: [])])'
        for name in ('Near', 'Listed', 'Other', 'Kits/deep/Third', 'Kits/deep/Third/Inside', 'Kits/.build/Fetched'):
            self.file('Packages/%s/Package.swift' % name, manifest % ((os.path.basename(name),) * 3))
        path = self.project({'L': {'isa': 'XCLocalSwiftPackageReference', 'relativePath': 'Packages/Near'}, 'A': {'isa': 'PBXFileReference', 'lastKnownFileType': 'wrapper', 'path': 'Packages/Listed', 'sourceTree': '<group>'},
                             'M': {'isa': 'XCLocalSwiftPackageReference', 'relativePath': 'Packages/Gone'}, 'F': {'isa': 'PBXFileSystemSynchronizedRootGroup', 'path': 'Packages/Kits', 'sourceTree': '<group>'}}, groups=['A', 'F'])
        self.assertEqual(project.package_tests(str(path)), {'NearTests': self.dir / 'Packages/Near', 'ListedTests': self.dir / 'Packages/Listed', 'ThirdTests': self.dir / 'Packages/Kits/deep/Third'})

    def test_the_tests_of_a_project(self):
        unit, ui = 'com.apple.product-type.bundle.unit-test', 'com.apple.product-type.bundle.ui-testing'
        def target(name, kind, settings, **more):
            return {name: {'isa': 'PBXNativeTarget', 'name': name, 'productType': kind, 'buildConfigurationList': name + 'L', 'productReference': name + 'R', **more},
                    name + 'R': {'isa': 'PBXFileReference', 'path': name + '.xctest', 'sourceTree': 'BUILT_PRODUCTS_DIR'},
                    name + 'L': {'isa': 'XCConfigurationList', 'buildConfigurations': [name + 'C']}, name + 'C': {'isa': 'XCBuildConfiguration', 'name': 'Debug', 'buildSettings': settings}}
        needs = {'D': {'isa': 'PBXTargetDependency', 'target': 'T'}}
        path = self.project({'P': {'targets': ['T', 'Inside', 'Alone', 'Taps', 'Mac', 'Hosted']}, **needs,
                             **target('Inside', unit, {'TEST_HOST': '$(BUILT_PRODUCTS_DIR)/App.app/App'}, dependencies=['D'], buildPhases=['S'], fileSystemSynchronizedGroups=['F']),
                             **target('Alone', unit, {'TEST_HOST': ''}, dependencies=['D']), **target('Taps', ui, {'TEST_TARGET_NAME': 'App'}),
                             **target('Mac', unit, {'SDKROOT': 'macosx'}), **target('Hosted', unit, {'TEST_HOST': '$(BUILT_PRODUCTS_DIR)/App.app/Contents/MacOS/App'}),
                             'S': {'isa': 'PBXSourcesBuildPhase', 'files': ['B']}, 'B': {'isa': 'PBXBuildFile', 'fileRef': 'A'}, 'A': {'isa': 'PBXFileReference', 'path': 'One.swift', 'sourceTree': '<group>'},
                             'F': {'isa': 'PBXFileSystemSynchronizedRootGroup', 'path': 'More', 'sourceTree': '<group>'}}, groups=['A', 'F'], files=['One.swift', 'More/a/Two.swift'])
        found = {one['name']: one for one in project.tests(str(path))}
        self.assertEqual({name: (one['kind'], one['app'], one['product']) for name, one in found.items()},
                         {'Inside': ('unit', 'App', 'Inside.xctest'), 'Alone': ('unit', None, 'Alone.xctest'), 'Taps': ('ui', 'App', 'Taps.xctest')})
        self.assertEqual(found['Inside']['sources'], [str(self.dir / 'One.swift'), str(self.dir / 'More/a/Two.swift')])


if __name__ == '__main__':
    unittest.main()
