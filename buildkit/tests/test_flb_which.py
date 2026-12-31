"""The command flb: which project a folder is, and what it says of one that it cannot build"""
import contextlib
import io

from support import Case, load, unittest

flb = load('flb')


class WhichProject(Case):
    def test_kinds(self):
        self.file('a/App.xcodeproj/project.pbxproj')
        self.file('a/x.swift')
        self.file('b/Package.swift')
        self.file('c/Views/x.swift')
        self.assertEqual(flb.kind_of(self.dir / 'a'), ('xcodeproj', self.dir / 'a/App.xcodeproj'))
        self.assertEqual(flb.kind_of(self.dir / 'a/App.xcodeproj'), ('xcodeproj', self.dir / 'a/App.xcodeproj'))
        self.assertEqual(flb.kind_of(self.dir / 'b/Package.swift'), ('package', self.dir / 'b'))
        self.assertEqual(flb.kind_of(self.dir / 'c'), ('swift', self.dir / 'c'))

    def test_workspaces_and_pods(self):
        self.file('a/App.xcodeproj/project.pbxproj')
        self.file('a/App.xcworkspace/contents.xcworkspacedata')
        self.assertEqual(flb.kind_of(self.dir / 'a'), ('workspace', self.dir / 'a/App.xcworkspace'))
        self.assertEqual(flb.kind_of(self.dir / 'a/App.xcworkspace'), ('workspace', self.dir / 'a/App.xcworkspace'))
        self.assertEqual(flb.kind_of(self.dir / 'a/App.xcodeproj'), ('xcodeproj', self.dir / 'a/App.xcodeproj'))
        self.file('a/Podfile')                                  # the project alone would not find its pods
        for path in ('a', 'a/App.xcworkspace', 'a/App.xcodeproj'):
            self.assertEqual(flb.kind_of(self.dir / path), ('pods', self.dir / 'a'))

    def test_react_native_and_expo(self):
        for name, asked in (('bare', '{"dependencies": {"react-native": "1"}}'), ('expo', '{"dependencies": {"expo": "1", "react-native": "1"}}')):
            self.file(name + '/package.json', asked)
            self.file(name + '/ios/Podfile')
            self.file(name + '/ios/App.xcworkspace/a')
            for path in (name, name + '/ios', name + '/ios/App.xcworkspace'):
                with self.subTest(path):
                    self.assertEqual(flb.kind_of(self.dir / path), ('javascript', self.dir / name))
        for text in ('{"dependencies": {"left-pad": "1"}}', '{"dependencies": []}', '[]', '{'):      # any project can have one, for its tools
            self.file('other/package.json', text)
            self.file('other/App.xcodeproj/project.pbxproj')
            self.assertEqual(flb.kind_of(self.dir / 'other'), ('xcodeproj', self.dir / 'other/App.xcodeproj'))

    def test_what_is_not_built_is_said(self):
        for files, why in ((['One.xcodeproj/a', 'Two.xcodeproj/a'], 'several projects.*One.xcodeproj, Two.xcodeproj'), (['a.txt'], 'no Xcode project')):
            with self.subTest(why):
                folder = self.dir / str(len(why))
                for one in files:
                    self.file(folder / one)
                with self.assertRaisesRegex(flb.Fail, why):
                    flb.kind_of(folder)

    def test_a_folder_above_the_project(self):
        self.file('repo/Tools/a.swift')
        self.file('repo/apps/ios/App.xcodeproj/project.pbxproj')
        self.file('repo/node_modules/x/Other.xcodeproj/project.pbxproj')
        with self.assertRaisesRegex(flb.Fail, 'holds no Xcode project itself.*: apps/ios/App.xcodeproj$'):
            flb.kind_of(self.dir / 'repo')
        package = self.file('repo/Package.swift')
        with self.assertRaisesRegex(flb.Fail, 'is a Swift package .*: apps/ios/App.xcodeproj$'):
            flb.kind_of(self.dir / 'repo')
        self.assertEqual(flb.kind_of(package), ('package', self.dir / 'repo'))

    def test_a_project_that_another_program_makes(self):
        for name, said in (('project.yml', 'xcodegen generate` first. XcodeGen runs on Linux too: buildkit/README.md '), ('Project.swift', 'tuist generate` first$')):
            empty = self.file('empty-%s/App.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved' % name, '{}').parents[3]
            self.assertEqual(flb.kind_of(empty.parent), ('xcodeproj', empty))
            self.file('empty-%s/%s' % (name, name), 'name: App')
            for path in (empty, empty.parent):
                with self.assertRaisesRegex(flb.Fail, 'App.xcodeproj holds no project, and %s beside it says how it is made; make it with `%s' % (name, said)):
                    flb.kind_of(path)
            self.file('empty-%s/Real.xcodeproj/project.pbxproj' % name)
            self.assertEqual(flb.kind_of(empty.parent), ('xcodeproj', empty.with_name('Real.xcodeproj')))
            self.file('%s/%s' % (said[:5], name))
            with self.assertRaisesRegex(flb.Fail, said):
                flb.kind_of(self.dir / said[:5])
        for number, (own, common, others, spec) in enumerate((('platform: tvOS', '', ['project-ios.yml'], ' --spec project-ios.yml'), ('platform: tvOS', '', ['a.yml', 'b.yml'], ''),
                                                              ('platform: [tvOS, iOS]', '', ['project-ios.yml'], ''), ('platform: tvOS', 'platform: iOS', ['project-ios.yml'], ''),
                                                              ('sources: [App]', '', ['project-ios.yml'], ''), ('platform: tvOS', '', [], ''))):
            with self.subTest(own=own, common=common, others=others):
                folder = self.file('spec-%d/project.yml' % number, 'include: common.yml\ntargets:\n  App:\n    type: application\n    %s\n' % own).parent
                self.file(folder / 'common.yml', 'targetTemplates:\n  Base:\n    %s\n' % common)
                for one in others:
                    self.file(folder / one, 'include: common.yml\ntargets:\n  App:\n    type: application\n    platform: iOS\n')
                with self.assertRaisesRegex(flb.Fail, 'make it with `xcodegen generate%s` first' % spec):
                    flb.kind_of(folder)
        self.file('xcode/project.yml', 'include: [made.yml]\n')
        with self.assertRaisesRegex(flb.Fail, r'Before that: made\.yml is not in the project\. '):
            flb.kind_of(self.dir / 'xcode')

    def test_submodules_that_are_not_there(self):
        self.file('repo/.git', 'gitdir: elsewhere')
        self.file('repo/.gitmodules', '[submodule "a"]\n\tpath = libs/a\n\turl = x\n[submodule "b"]\n\tpath = libs/b\n')
        self.file('repo/libs/a/file')
        (self.dir / 'repo/libs/b').mkdir()
        for folder in 'repo', 'repo/libs':
            said = io.StringIO()
            with contextlib.redirect_stderr(said):
                flb.submodules(self.dir / folder)
            self.assertIn('not checked out: libs/b. ', said.getvalue())


if __name__ == '__main__':
    unittest.main()
