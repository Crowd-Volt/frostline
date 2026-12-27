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
    def one(self, about, phone='26.5', **options):
        """What flb says of a project ABOUT which this is known; and then self.config is the configuration it takes"""
        project = flb.Project.__new__(flb.Project)
        project.options = Namespace(**{'config': None, 'ios': None, 'command': 'run', **options})
        project.config, said = project.options.config or 'Debug', io.StringIO()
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

    def test_an_app_for_a_newer_ios_than_the_phones(self):
        with self.assertRaisesRegex(flb.Fail, r'^App is made for iOS 27\.0 or later, and the phone here runs iOS 26\.5\. `--ios 26\.5` builds it for that one'):
            self.one(({'Debug': '27.0'}, []))
        self.assertIn('`--ios 26.5` builds it for that one', self.one(({'Debug': '27.0'}, []), command='build'), 'the app may be for somewhere else')
        for oldest, phone, given in (('27.0', '27.2', {}), ('27.0', None, {}), ('27.0', '26.5', {'ios': '26.5'}), ('26.5', '26.5', {}), (None, '26.5', {}), ('18.0', '26.5', {'ios': '27.0'})):
            self.assertEqual(self.one(({'Debug': oldest}, []), phone, **given), '')
        self.asked.assert_not_called()                          # Frostline is asked only when it matters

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

    def test_which_ios_the_engine_is_told(self):
        project = flb.Project.__new__(flb.Project)
        project.kind, project.jobs = 'xcodeproj', 4
        for ios in None, '26.5':
            project.options = Namespace(jobs=0, ios=ios)
            self.assertEqual(project.environment().get('FLB_IOS'), ios)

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


if __name__ == '__main__':
    unittest.main()
