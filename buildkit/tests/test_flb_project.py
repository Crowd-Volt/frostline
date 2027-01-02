"""flb before a build: what it reads in the project, what it asks of the phone, and what it tells the engine"""
import contextlib
import io
import sys
from argparse import Namespace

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
        with contextlib.redirect_stderr(said), unittest.mock.patch.object(ahead, 'phone_ios', return_value=phone) as self.asked, unittest.mock.patch.object(ahead.reader, 'about', return_value=about):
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
        for kind, names, words in (('javascript', ['Debug-a', 'Debug-b', 'Release'], 'Choose one with --config: Debug-a, Debug-b$'), ('flutter', ['Debug-dev', 'Release'], 'Choose one with --config: Debug-dev$'),
                                   ('flutter', ['Dev', 'Prod'], 'It has Dev, Prod, and only a Debug app can be built'),
                                   ('javascript', ['Dev', 'Prod'], 'Choose one with --config: Dev, Prod. No name has the word Debug in it, so the app will have its JavaScript inside$')):
            with self.assertRaisesRegex(flb.Fail, words):
                self.one((dict.fromkeys(names), []), kind=kind)
        with self.assertRaisesRegex(flb.Fail, 'has no configuration Beta. Choose one with --config: Debug, Release$'):
            self.one((dict.fromkeys(['Debug', 'Release']), []), kind='javascript', config='Beta')

    def test_an_app_for_a_newer_ios_than_the_phones(self):
        with self.assertRaisesRegex(flb.Fail, r'^App is made for iOS 27\.0 or later, and the phone here runs iOS 26\.5\. `--ios 26\.5` builds it for that one'):
            self.one(({'Debug': '27.0'}, []))
        self.assertIn('`--ios 26.5` builds it for that one', self.one(({'Debug': '27.0'}, []), command='build'), 'the app may be for somewhere else')
        for command, more in (('dev', {}), ('test', {'list': False})):
            with self.assertRaisesRegex(flb.Fail, r'`--ios 26\.5` builds it'):
                self.one(({'Debug': '27.0'}, []), command=command, **more)
        self.assertIn('builds it for that one', self.one(({'Debug': '27.0'}, []), command='test', list=True), 'the names of the tests need no phone')
        for oldest, phone, given in (('27.0', '27.2', {}), ('27.0', None, {}), ('27.0', '26.5', {'ios': '26.5'}), ('26.5', '26.5', {}), (None, '26.5', {}), ('18.0', '26.5', {'ios': '27.0'})):
            self.assertEqual(self.one(({'Debug': oldest}, []), phone, **given), '')
        self.asked.assert_not_called()                          # Frostline is asked only when it matters

    def test_a_line_of_xcodebuild_that_runs_tests(self):
        with self.assertRaisesRegex(flb.Fail, r'runs iOS 26\.5\. `IPHONEOS_DEPLOYMENT_TARGET=26\.5` builds it for that one'):
            self.one(({'Debug': '27.0'}, []), command='test', list=False, words=[])
        for name in ('IPHONEOS_DEPLOYMENT_TARGET', 'IPHONEOS_DEPLOYMENT_TARGET[sdk=iphonesimulator*]'):
            self.assertEqual(self.one(({'Debug': '27.0'}, []), command='test', list=False, words=[], settings=['A=b', name + '=26.0']), '', 'the line says so itself')

    def test_the_app_that_a_scheme_starts(self):
        project, schemes = flb.Project.__new__(flb.Project), flb.ours('schemes')
        with unittest.mock.patch.object(ahead, 'look') as look, unittest.mock.patch.object(schemes, 'find') as find:
            find.return_value.runs.return_value = 'App'
            for words, scheme, asked in (((), True, ['App']), ((), False, ['Named']), (('--only', 'packages'), True, [])):
                look.reset_mock()
                project.words, project.looked = words, False
                project.look(self.dir, 'Named', scheme)
                project.look(self.dir, 'Named', scheme)                 # `flb dev` builds one project many times
                self.assertEqual([one.args[2] for one in look.call_args_list], asked)

    def test_the_scheme_is_chosen_for_the_configuration_that_is_built(self):
        """A project without Debug gets another configuration here, and that one says which of several schemes builds"""
        project, schemes = flb.Project.__new__(flb.Project), ahead.schemes
        project.scheme, project.config, project.options = None, 'Debug', Namespace(target=None)
        def look(path, app, scheme): project.config, self.looked = 'Beta', (app, scheme)
        with unittest.mock.patch.object(schemes, 'for_app', return_value=('One', True)) as taken, unittest.mock.patch.object(schemes, 'without') as without:
            with unittest.mock.patch.multiple(project, application=lambda path: 'App', look=look, create=True):
                self.assertEqual(ahead.chosen(project, self.dir), ('One', True))
            self.assertEqual((taken.call_args.args, self.looked), ((self.dir, 'App', 'Beta'), ('App', False)))
            project.options.target = 'App'
            self.assertEqual(ahead.chosen(project, self.dir), ('App', False))
            without.assert_called_once_with(self.dir, 'App', 'Beta')
            project.options.words = []
            self.assertEqual(ahead.chosen(project, self.dir), ('App', False), '-target in a line of xcodebuild')
            without.assert_called_once()
            project.scheme = 'Two'
            self.assertEqual(ahead.chosen(project, self.dir), ('Two', True))
            project.scheme, project.options.target, taken.side_effect = None, None, schemes.Failed('no')
            with unittest.mock.patch.multiple(project, application=lambda path: 'App', look=look, create=True), self.assertRaisesRegex(flb.Fail, 'no'):
                ahead.chosen(project, self.dir)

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


class AFolderOfSwift(Case):
    def test_a_debug_program_names_a_module_that_stays_where_it_is(self):
        """with -g alone the compiler took a folder in /tmp, with another name each time: two clean builds of the same source differed"""
        words = flb.words_for('Debug', self.dir / 'App')
        self.assertEqual(words[words.index('-emit-module-path') + 1], str(self.dir / 'App.swiftmodule'))
        self.assertIn('-g', words)
        self.assertIn('-emit-executable', words)  # a path for the module alone makes no program
        self.assertEqual(flb.words_for('Release', self.dir / 'App'), ['-O'])


class TheWholeCommand(ProjectCase):
    def test_which_configuration_is_built(self):
        bkit = self.stand_in(self.dir / 'kit/bin/bkit', 'sys.exit(1)')
        for name in 'Dev', 'Debug':
            path = self.project({'PC': {'name': name}, 'TC': {'name': name}}, settings={'IPHONEOS_DEPLOYMENT_TARGET': '18.0'})
            said = self.run_tool(sys.executable, ROOT / 'flb', 'build', path, code=1, env={'FLB_CACHE': str(self.dir / 'cache'), 'BKIT_PREFIX': str(self.dir / 'kit')})
            self.assertEqual((self.said(bkit)[-1][-1], 'no configuration Debug; Dev is taken' in said.stderr), (name, name == 'Dev'))
            self.assertEqual('is taken' in said.stderr, name == 'Dev')


if __name__ == '__main__':
    unittest.main()
