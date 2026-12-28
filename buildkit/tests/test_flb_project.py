"""flb before a build: what it reads in the project, what it asks of the phone, and what it tells the engine"""
import contextlib
import io
import json
import plistlib
import re
import sys
from argparse import Namespace
from pathlib import Path

from support import ROOT, Case, load, unittest
from test_project import ProjectCase

flb = load('flb')
ahead = flb.ours('ahead')


class BeforeTheBuild(Case):
    """What can be read in the project: a configuration that it does not have, an iOS that no phone has"""
    def one(self, about, phone='26.5', kind='xcodeproj', settings=(), **options):
        """What flb says of a project ABOUT which this is known; and then self.config is the configuration it takes"""
        project = flb.Project.__new__(flb.Project)
        project.options = Namespace(**{'config': None, 'ios': None, 'command': 'run', **options})
        project.kind, project.config, project.settings, said = kind, project.options.config or 'Debug', settings, io.StringIO()
        with contextlib.redirect_stderr(said), unittest.mock.patch.object(ahead, 'phone_ios', return_value=phone) as self.asked, unittest.mock.patch.object(ahead.reader, 'about', return_value=about), \
                unittest.mock.patch.object(ahead.reader, 'launch_page', return_value=None):
            ahead.look(project, self.dir / 'App.xcodeproj', 'App', flb.frostline)
        self.config = project.config
        return said.getvalue()

    def test_no_configuration_debug(self):
        for names, started, wanted, words in (('Debug Release', 'Release', 'Debug', ''), ('Dev Prod', '', 'Dev', 'Dev is taken. '), ('Dev Prod', 'Prod', 'Prod', 'Prod is taken, in which a scheme of the project starts the app. '),
                                              ('Debug-A Prod', 'Prod Debug-A', 'Debug-A', 'Debug-A is taken, '), ('', '', 'Debug', '')):
            said = self.one((dict.fromkeys(names.split()), started.split()))
            self.assertEqual(self.config, wanted)
            self.assertIn(words, said)
            self.assertEqual(bool(said), bool(words), said)

    def test_a_choice_that_a_person_has_to_make(self):
        for names, started, given in (('Alpha Beta', '', {}), ('Dev Prod', 'Dev', {'config': 'Debug'})):
            with self.assertRaisesRegex(flb.Fail, 'has no configuration Debug. Choose one with --config: %s' % names.replace(' ', ', ')):
                self.one((dict.fromkeys(names.split()), started.split()), **given)

    def test_an_app_whose_scripts_look_for_the_word_debug(self):
        self.one((dict.fromkeys(['Dev', 'Debug-dev', 'Release']), ['Dev']), kind='javascript')
        self.assertEqual(self.config, 'Debug-dev')
        for kind, names, words in (('javascript', ['Debug-a', 'Debug-b', 'Release'], 'Choose one with --config: Debug-a, Debug-b$'),
                                   ('javascript', ['Dev', 'Prod'], 'Choose one with --config: Dev, Prod. No name has the word Debug in it, so the app will have its JavaScript inside$')):
            with self.assertRaisesRegex(flb.Fail, words):
                self.one((dict.fromkeys(names), []), kind=kind)
        with self.assertRaisesRegex(flb.Fail, 'has no configuration Beta. Choose one with --config: Debug, Release$'):
            self.one((dict.fromkeys(['Debug', 'Release']), []), kind='javascript', config='Beta')

    def test_an_app_for_a_newer_ios_than_the_phones(self):
        with self.assertRaisesRegex(flb.Fail, r'^App is made for iOS 27\.0 or later, and the phone here runs iOS 26\.5\. `--ios 26\.5` builds it for that one'):
            self.one(({'Debug': '27.0'}, []))
        self.assertIn('`--ios 26.5` builds it for that one', self.one(({'Debug': '27.0'}, []), command='build'), 'the app may be for somewhere else')
        for oldest, phone, given in (('27.0', '27.2', {}), ('27.0', None, {}), ('27.0', '26.5', {'ios': '26.5'}), ('26.5', '26.5', {}), (None, '26.5', {}), ('18.0', '26.5', {'ios': '27.0'})):
            self.assertEqual(self.one(({'Debug': oldest}, []), phone, **given), '')
        self.asked.assert_not_called()                          # Frostline is asked only when it matters

    def test_a_line_of_xcodebuild(self):
        self.assertIn('runs iOS 26.5. `IPHONEOS_DEPLOYMENT_TARGET=26.5` builds it for that one', self.one(({'Debug': '27.0'}, []), command='xcodebuild', words=[]))
        for name in ('IPHONEOS_DEPLOYMENT_TARGET', 'IPHONEOS_DEPLOYMENT_TARGET[sdk=iphonesimulator*]'):
            self.assertEqual(self.one(({'Debug': '27.0'}, []), command='xcodebuild', words=[], settings=['A=b', name + '=26.0']), '', 'the line says so itself')

    def test_the_app_that_a_scheme_starts(self):
        project, schemes = flb.Project.__new__(flb.Project), flb.ours('schemes')
        with unittest.mock.patch.object(ahead, 'look') as look, unittest.mock.patch.object(schemes, 'find') as find:
            find.return_value.runs.return_value = 'App'
            for words, scheme, asked in (((), True, ['App']), ((), False, ['Named']), (('--only', 'packages'), True, [])):
                look.reset_mock()
                project.words = words
                project.look(self.dir, 'Named', scheme)
                self.assertEqual([one.args[2] for one in look.call_args_list], asked)

    def test_a_project_that_names_no_ios(self):
        """It is made for the iOS of the SDK, as in Xcode"""
        with unittest.mock.patch.object(ahead.packages, 'KIT', self.kit()):
            with self.assertRaisesRegex(flb.Fail, r'^App is made for iOS 27\.3 or later \(its project names no iOS, .*\), and the phone here runs iOS 26\.5\. `--ios 26\.5` builds it for that one'):
                self.one(({'Debug': ''}, []))
            self.assertEqual(self.one(({'Debug': ''}, []), ios='26.5'), '')
            self.assertEqual(self.one(({'Debug': ''}, []), phone='27.3'), '')

    def test_a_package_for_a_newer_ios_than_asked_for(self):
        def look(ios, *platforms):
            return ahead.package(ios, {'platforms': [{'platformName': name, 'version': version} for name, version in platforms]})
        with self.assertRaisesRegex(flb.Fail, r'^Package\.swift makes this app for iOS 27\.0, and --ios does not .* Write \.iOS\("26\.5"\) there'):
            look('26.5', ('macos', '27.0'), ('ios', '27.0'))
        for given in ((None, ('ios', '27.0')), ('26.5', ('ios', '18.0')), ('26.5', ('macos', '27.0')), ('26.5',)):
            look(*given)
        ahead.package('26.5', {})

    def test_the_ios_of_the_phone(self):
        checks = [{'name': 'kit', 'saw': 'iOS 1.0'}, {'name': 'runtime', 'saw': 'iOS 26.5 (23F73)'}]
        for answer, wanted in (({'checks': checks}, '26.5'), ({'checks': []}, None), ({'ok': False, 'message': 'no'}, None), ({'checks': [{'name': 'runtime', 'saw': None}]}, None)):
            self.assertEqual(ahead.phone_ios(lambda *words, **more: answer), wanted)
        with unittest.mock.patch.dict('os.environ', {'FROSTLINE': str(self.dir / 'nobody')}):
            self.assertIsNone(ahead.phone_ios(flb.frostline))

    def test_how_many_compilers_and_which_ios_the_engine_is_told(self):
        project = flb.Project.__new__(flb.Project)
        project.kind, project.jobs = 'xcodeproj', 4
        for jobs, ios, wanted in ((0, None, (None, None)), (2, '26.5', ('2', '26.5'))):
            project.options = Namespace(jobs=jobs, ios=ios)
            env = project.environment()
            self.assertEqual((env.get('SchedulerLaneWidth'), env.get('FLB_IOS')), wanted)

    def test_a_version_that_is_none(self):
        for text in ('new', '26.', '26.5b'):
            with self.assertRaises(flb.argparse.ArgumentTypeError):
                ahead.version(text)


class TheWholeCommand(ProjectCase):
    def test_which_configuration_is_built(self):
        bkit = self.stand_in(self.dir / 'kit/bin/bkit', 'sys.exit(1)')
        for name in 'Dev', 'Debug':
            path = self.project({'PC': {'name': name}, 'TC': {'name': name}}, settings={'IPHONEOS_DEPLOYMENT_TARGET': '18.0'})
            said = self.run_tool(sys.executable, ROOT / 'flb', 'build', path, code=1, env={'FLB_CACHE': str(self.dir / 'cache'), 'BKIT_PREFIX': str(self.dir / 'kit')})
            self.assertEqual((self.said(bkit)[-1][-1], 'no configuration Debug; Dev is taken' in said.stderr), (name, name == 'Dev'))
            self.assertEqual('is taken' in said.stderr, name == 'Dev')

    def with_a_storyboard(self, *names, info=None):
        """A project whose app takes the interface files NAMES, written as Xcode writes it"""
        objects = {'S': {'isa': 'PBXResourcesBuildPhase', 'files': ['B%d' % at for at in range(len(names))]}}
        for at, name in enumerate(names):
            objects.update({'B%d' % at: {'isa': 'PBXBuildFile', 'fileRef': 'F%d' % at}, 'F%d' % at: {'isa': 'PBXFileReference', 'path': 'App/' + name, 'sourceTree': '<group>'}})
        path = self.project(objects, target={'buildPhases': ['S']}, settings={'INFOPLIST_FILE': 'App/Info.plist', 'IPHONEOS_DEPLOYMENT_TARGET': '18.0'}, groups=['F%d' % at for at in range(len(names))])
        self.file('App/Info.plist', plistlib.dumps({'UILaunchStoryboardName': 'Launch Screen', 'CFBundleName': 'App'} if info is None else info))
        file = Path(path, 'project.pbxproj')
        text = file.read_text()
        for at, name in enumerate(names):                       # Xcode writes a file's name behind its identifier, and each file of a phase on a line of its own
            text = re.sub(r'"B%d"( = \{[^}]*\};|,)' % at, lambda found: '\n"B%d" /* %s in Resources */%s\n' % (at, name, found[1]), text)
        file.write_text(text)
        return Path(path)

    def test_a_storyboard_that_is_only_the_launch_page(self):
        """What flb says to do is done here as it stands, and after it the app has a page and no storyboard"""
        bkit = self.stand_in(self.dir / 'kit/bin/bkit', 'sys.exit(1)')
        env = {'FLB_CACHE': str(self.dir / 'cache'), 'BKIT_PREFIX': str(self.dir / 'kit')}
        path = self.with_a_storyboard('Launch Screen.storyboard')
        said = self.run_tool(sys.executable, ROOT / 'flb', 'build', path, code=1, env=env).stderr
        self.assertIn('App has a storyboard for the page that iOS shows while the app starts', said)
        self.assertFalse(Path(str(bkit) + '.said').exists(), 'the build does not begin')
        lines = [line for line in said.splitlines() if line.startswith('  ')]
        self.assertEqual(len(lines), 2, said)
        with unittest.mock.patch.object(ahead.packages, 'KIT', ROOT):
            with self.assertRaises(ahead.Fail) as told:
                ahead.launch_page(Namespace(kind='xcodeproj', config='Debug'), path, 'App')
        self.run_tool('bash', '-euc', '\n'.join(line for line in str(told.exception).splitlines() if line.startswith('  ')))
        self.assertEqual(plistlib.loads((self.dir / 'App/Info.plist').read_bytes()), {'CFBundleName': 'App', 'UILaunchScreen': {}})
        self.assertNotIn('in Resources */', (path / 'project.pbxproj').read_text())
        self.run_tool(sys.executable, ROOT / 'flb', 'build', path, code=1, env=env)
        self.assertEqual(self.said(bkit)[-1][-1], 'Debug', 'now it is built')

    def test_a_storyboard_that_a_package_opens_itself(self):
        """expo-splash-screen before 55 opens it by its name, and the app would end there without it"""
        path = self.with_a_storyboard('Launch Screen.storyboard')
        one = Namespace(kind='javascript', config='Debug', root=self.dir / 'apps/mine')
        for version, words in (('31.0.13', r'expo-splash-screen 31\.0\.13 ends an app that comes without Launch Screen\.storyboard\.'), ('0.30.10', 'expo-splash-screen 0'), ('55.0.25', 'These two lines'), (None, 'These two lines')):
            package = self.file('node_modules/expo-splash-screen/package.json', json.dumps({'version': version}) if version else '')
            with self.assertRaisesRegex(ahead.Fail, words):
                ahead.launch_page(one, path, 'App')
        package.unlink()

    def test_a_storyboard_that_the_app_needs(self):
        """The build says that it cannot make it: to take it out would take a page of the app away"""
        for names, info in ((['Main.storyboard'], None), (['Launch Screen.storyboard', 'Main.storyboard'], None), (['Launch Screen.storyboard', 'Cell.xib'], None), ([], None),
                            (['Launch Screen.storyboard'], {'UILaunchStoryboardName': 'Launch Screen', 'UILaunchScreen': {}}), (['Launch Screen.storyboard'], {})):
            self.assertIsNone(ahead.reader.launch_page(str(self.with_a_storyboard(*names, info=info)), 'App', 'Debug'), names)

    def test_a_storyboard_in_the_format_of_xcode_27(self):
        """The two lines are for project.pbxproj; without it the build says what it cannot make"""
        self.file('New.xcodeproj/project.xcproj', json.dumps({'configurations': [{'name': 'Debug'}], 'files': [{'path': 'App', 'kind': 'group', 'children': [{'path': 'Launch.storyboard', 'target-membership': ['App/resources']}]}],
                                                              'targets': [{'name': 'App', 'product-type': 'application', 'build-phases': ['resources'], 'build-settings': {'INFOPLIST_FILE': 'App/Info.plist'}}]}))
        self.file('App/Info.plist', plistlib.dumps({'UILaunchStoryboardName': 'Launch'}))
        path = str(self.dir / 'New.xcodeproj')
        self.assertEqual(ahead.reader.applications(path), ['App'])
        self.assertIsNone(ahead.reader.launch_page(path, 'App', 'Debug'))

    def test_a_storyboard_in_the_format_of_xcode_27(self):
        """The two lines are for project.pbxproj; without it the build says what it cannot make"""
        self.file('New.xcodeproj/project.xcproj', json.dumps({'configurations': [{'name': 'Debug'}], 'files': [{'path': 'App', 'kind': 'group', 'children': [{'path': 'Launch.storyboard', 'target-membership': ['App/resources']}]}],
                                                              'targets': [{'name': 'App', 'product-type': 'application', 'build-phases': ['resources'], 'build-settings': {'INFOPLIST_FILE': 'App/Info.plist'}}]}))
        self.file('App/Info.plist', plistlib.dumps({'UILaunchStoryboardName': 'Launch'}))
        path = str(self.dir / 'New.xcodeproj')
        self.assertEqual(ahead.reader.applications(path), ['App'])
        self.assertIsNone(ahead.reader.launch_page(path, 'App', 'Debug'))


if __name__ == '__main__':
    unittest.main()
