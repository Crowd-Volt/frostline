"""swb/schemes.py: which schemes a project has, those that Xcode makes by itself too, and what each says about a build"""
import contextlib
import io
import json
import os
import subprocess
import sys

from support import ROOT, Case, unittest

sys.path.insert(0, str(ROOT / 'swb'))
import project                      # noqa: E402
import schemes                      # noqa: E402
import testplan                     # noqa: E402

APP, FRAMEWORK, UNIT = 'com.apple.product-type.application', 'com.apple.product-type.framework', 'com.apple.product-type.bundle.unit-test'
SHELL = 'Xcode.IDEStandardExecutionActionsCore.ExecutionActionType.ShellScriptAction'


def reference(name, product, container='App.xcodeproj'):
    return '<BuildableReference BuildableIdentifier="primary" BlueprintIdentifier="%s-ID" BuildableName="%s" BlueprintName="%s" ReferencedContainer="container:%s"/>' % (name, product, name, container)


def entry(name, product, words='', **more):
    return '<BuildActionEntry %s>%s</BuildActionEntry>' % (words, reference(name, product, **more))


def scheme(entries, words='', before='', launch='', rest='', config='Beta'):
    return '<?xml version="1.0" encoding="UTF-8"?>\n<Scheme LastUpgradeVersion="2730" version="1.7"><BuildAction %s>%s<BuildActionEntries>%s</BuildActionEntries></BuildAction><LaunchAction buildConfiguration="%s">%s</LaunchAction>%s</Scheme>' \
        % (words, '<PreActions>%s</PreActions>' % before if before else '', entries, config, '<BuildableProductRunnable runnableDebuggingMode="0">%s</BuildableProductRunnable>' % launch if launch else '', rest)


def script(text, shell='', kind=SHELL):
    return '<ExecutionAction ActionType="%s"><ActionContent title="Own" scriptText="%s" %s/></ExecutionAction>' % (kind, text, shell)


class Schemes(Case):
    def setUp(self):
        super().setUp()
        schemes.project.cache_clear()
        self.path = str(self.project('App', App=APP, Kit=FRAMEWORK, Tests=UNIT))

    def project(self, name, *links, **targets):
        text = ''.join('%s_ID = { isa = PBXNativeTarget; name = %s; productType = "%s"; };\n' % (one, one, kind) for one, kind in targets.items())
        text += ''.join('L%d = { isa = XCSwiftPackageProductDependency; productName = "%s"; };\n' % one for one in enumerate(links))
        self.file(name + '.xcodeproj/project.pbxproj', '// !$*UTF8*$!\n{ objects = { P0 = { isa = PBXProject; targets = (%s); };\n%s}; rootObject = P0; }\n' % (', '.join(one + '_ID' for one in targets), text))
        return self.dir / (name + '.xcodeproj')

    def shared(self, name, text, place='App.xcodeproj/xcshareddata/xcschemes'):
        self.file('%s/%s.xcscheme' % (place, name), text)

    def workspace(self, *names):
        self.file('All.xcworkspace/contents.xcworkspacedata', '<Workspace version="1.0">%s</Workspace>' % ''.join('<FileRef location="group:%s.xcodeproj"/>' % one for one in names))
        return str(self.dir / 'All.xcworkspace')

    def test_the_ones_that_xcode_makes(self):
        self.project('App', 'Alamo', 'plugin:Lint', App=APP, Kit=FRAMEWORK, Tests=UNIT)
        self.assertEqual(schemes.names(self.path), ['Alamo', 'App', 'Kit', 'Tests'], 'one for each target, and one for each product of a package that is linked')
        one = schemes.find(self.path, 'App')
        self.assertEqual(([each['name'] for each in one.entries()], one.runs(), one.configuration(), one.configuration('archive'), one.implicit(), one.one_after_the_other()), (['App'], 'App', 'Debug', 'Release', True, False))
        self.assertEqual((one.entries()[0]['project'], one.entries()[0]['identity'], one.actions('Pre')), (self.path, 'App_ID', []))
        tests = schemes.find(self.path, 'Tests')
        self.assertEqual((tests.entries(), len(tests.entries('Testing')), tests.runs()), ([], 1, None))
        self.assertEqual([each['name'] for each in schemes.find(self.path, 'Alamo').entries()], ['Alamo'])
        self.assertEqual(list(self.dir.rglob('*.xcscheme')), [], 'and nothing is written into the project')

    def test_with_a_file_xcode_makes_none(self):
        self.shared('Everything', scheme(entry('App', 'App.app', 'buildForRunning="YES"') + entry('Tests', 'Tests.xctest', 'buildForRunning="NO" buildForTesting="YES"') + entry('Kit', 'Kit.framework'), launch=reference('App', 'App.app'),
                                         rest='<TestAction buildConfiguration="Test"/><ArchiveAction buildConfiguration="Store"/>'))
        one = schemes.find(self.path, 'Everything')
        self.assertEqual(schemes.names(self.path), ['Everything'])
        self.assertEqual([[each['name'] for each in one.entries(purpose)] for purpose in ('Running', 'Testing')], [['App', 'Kit'], ['App', 'Tests', 'Kit']])
        self.assertEqual([one.configuration(action) for action in ('build', 'test', 'build-for-testing', 'archive', 'analyze', 'profile')], ['Beta', 'Test', 'Test', 'Store', 'Debug', 'Release'])
        self.assertEqual(one.entries()[0], {'identity': 'App-ID', 'name': 'App', 'project': self.path, 'product': 'App.app'})
        self.assertEqual(schemes.find(self.path, 'App').runs(), 'App', 'a target can still be named')
        with self.assertRaisesRegex(schemes.Failed, 'The project named "App" does not contain a scheme named "None". These are there: Everything$'):
            schemes.find(self.path, 'None')
        self.shared('Broken', '<Scheme')
        with self.assertRaisesRegex(schemes.Failed, 'Broken.xcscheme cannot be read'):
            schemes.find(self.path, 'Broken')

    def test_a_target_by_its_identifier(self):
        """Xcode 27.1 can save a reference without the name of the target. And a target that was renamed keeps its identifier."""
        def bare(name, product, old=''):
            return reference(name, product).replace(name + '-ID', name + '_ID').replace('BlueprintName="%s"' % name, old and 'BlueprintName="%s"' % old)
        entries = ''.join('<BuildActionEntry>%s</BuildActionEntry>' % bare(*one) for one in (('App', 'App.app'), ('Kit', 'Kit.framework'), ('Gone', 'Gone.app')))
        tests = '<TestAction><Testables><TestableReference skipped="NO">%s</TestableReference></Testables></TestAction>' % bare('Tests', 'Tests.xctest')
        self.shared('Bare', scheme(entries, launch=bare('App', 'App.app'), rest=tests, config='Staging'))
        one = schemes.find(self.path, 'Bare')
        self.assertEqual(([(each['name'], each['identity']) for each in one.entries()], one.runs()), ([('App', 'App_ID'), ('Kit', 'Kit_ID')], 'App'), 'and one that is gone is left out')
        self.assertEqual([one.name for one in schemes.starting(self.path, 'App')], ['Bare'])
        self.assertEqual(testplan.of_scheme(one).targets[0][0], 'Tests')
        self.shared('Bare', scheme(entries, launch=bare('App', 'App.app', 'Before')))
        self.assertEqual(schemes.find(self.path, 'Bare').runs(), 'App', 'the identifier counts and not the name from before')
        self.shared('Bare', scheme('<BuildActionEntry>%s</BuildActionEntry>' % reference('Alamo', 'Alamo', '').replace('Alamo-ID', 'Alamo').replace('BlueprintName="Alamo"', '')))
        self.assertEqual([each['name'] for each in schemes.find(self.path, 'Bare').entries()], ['Alamo'], 'a target of a package')

    def test_an_app_that_the_scheme_only_starts(self):
        def built(text):
            self.shared('Starts', text)
            one = schemes.find(self.path, 'Starts')
            return [[each['name'] for each in one.entries(purpose)] for purpose in ('Running', 'Archiving', 'Testing')]
        app, no = reference('App', 'App.app'), 'buildForRunning="NO" buildForArchiving="NO"'
        self.assertEqual(built(scheme('', launch=app)), [['App'], ['App'], []])
        self.assertEqual(built(scheme(entry('Kit', 'Kit.framework'), launch=app)), [['Kit', 'App'], ['Kit', 'App'], ['Kit']])
        self.assertEqual(built(scheme(entry('App', 'App.app', no) + entry('Kit', 'Kit.framework'), launch=app)), [['App', 'Kit'], ['Kit'], ['App', 'Kit']], 'in its place in the list, and once')
        profile = '<ProfileAction><BuildableProductRunnable>%s</BuildableProductRunnable></ProfileAction>' % reference('Kit', 'Kit.framework')
        self.assertEqual(built(scheme('', launch=app, rest=profile)), [['App'], ['App', 'Kit'], []])

    def test_a_workspace(self):
        self.project('Other', App=APP, Only=APP)
        both = self.workspace('App', 'Other')
        self.assertEqual(schemes.names(both), ['App', 'Kit', 'Only', 'Tests'])
        self.assertEqual(schemes.find(both, 'Only').entries()[0]['project'], str(self.dir / 'Other.xcodeproj'))
        with self.assertRaisesRegex(schemes.Failed, '2 projects of the workspace have a target App and none has a scheme of that name: App.xcodeproj, Other.xcodeproj'):
            schemes.find(both, 'App')
        for number, place in enumerate(('Other.xcodeproj/xcuserdata/me.xcuserdatad/xcschemes', 'Other.xcodeproj/xcshareddata/xcschemes', 'App.xcodeproj/xcshareddata/xcschemes', 'All.xcworkspace/xcshareddata/xcschemes')):
            self.shared('App', scheme(entry('App', 'App.app')), place)
            self.assertEqual(schemes.files(both)['App'], self.dir / place / 'App.xcscheme', number)
        self.assertEqual(schemes.find(both, 'App').entries()[0]['project'], self.path, 'a path begins where the workspace lies')
        self.shared('Pack', scheme(entry('Alamo', 'Alamo', container='')), 'All.xcworkspace/xcshareddata/xcschemes')
        self.assertEqual(schemes.find(both, 'Pack').entries()[0]['project'], None, 'a target of a package')

    def test_which_scheme_an_app_is_built_by(self):
        """A build of an app alone takes the shared scheme that starts it, when that has scripts: they can make files that the app needs"""
        def found(app='App'):
            taken, others = schemes.with_scripts(self.path, app, 'Debug')
            return [one.name for one in [taken] if one] + others
        self.assertEqual(found(), [])
        self.shared('First', scheme(entry('App', 'App.app'), before=script('a')))
        self.assertEqual((found(), found('Kit')), (['First'], []))
        self.shared('Second', scheme(entry('App', 'App.app'), before=script('b')))
        self.assertEqual(found(), ['First', 'Second'])
        self.shared('App', scheme(entry('App', 'App.app')))
        self.assertEqual(found(), [], 'the one with the name of the app counts, and it has none')
        self.shared('App', scheme(entry('App', 'App.app'), before=script('a')))
        self.assertEqual(found(), ['App', 'Second'], 'First has the same')

    def test_it_is_said_once(self):
        """`flb dev` asks before every build"""
        self.shared('First', scheme(entry('App', 'App.app'), before=script('a')))
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual([schemes.for_app(self.path, 'App') for _ in range(3)], [('First', True)] * 3)
        self.assertEqual(said.getvalue().count('the scheme First starts this app and has scripts'), 1)

    def test_of_several_the_one_that_starts_the_app_in_this_configuration(self):
        def choice(config, app='App'):
            schemes.once.cache_clear()
            with contextlib.redirect_stderr(io.StringIO()) as said:
                return schemes.for_app(self.path, app, config), said.getvalue()
        for name, config, text in (('Alpha', 'Release', 'a'), ('Beta', 'Debug', 'b'), ('Gamma', 'Debug', 'b')):
            self.shared(name, scheme(entry('App', 'App.app'), before=script(text), config=config))
        (chosen, whole), said = choice('Debug')
        self.assertEqual((chosen, whole), ('Beta', True))
        self.assertIn('--target App builds without them. Alpha has other scripts: --scheme Alpha builds by that one\n', said)
        self.assertEqual(choice('Release')[0], ('Alpha', True))
        self.assertIn('Beta, Gamma have other scripts: --scheme NAME builds by that one\n', choice('Release')[1])
        self.assertEqual(choice('Staging')[0], ('Alpha', True), 'none of them says it')
        self.assertEqual(choice('Debug', 'Kit'), (('Kit', False), ''))
        self.shared('Alpha', scheme(entry('App', 'App.app'), before=script('b')))
        self.assertTrue(choice('Debug')[1].endswith('--target App builds without them\n'), 'all have the same, so there is nothing to choose')
        self.shared('App', scheme(entry('App', 'App.app'), before=script('app'), config='Debug'))
        self.shared('Alpha', scheme(entry('App', 'App.app'), before=script('b'), config='Release'))
        self.assertEqual([choice(one)[0][0] for one in ('Debug', 'Release', 'Staging')], ['App', 'Alpha', 'App'], 'the configuration goes before the name')
        self.shared('Alpha', scheme(entry('App', 'App.app'), config='Release'))
        self.assertEqual(choice('Release')[0], ('App', True), 'nobody has scripts for it')
        self.shared('Alpha', scheme(entry('App', 'App.app'), before=script('b')))
        self.shared('App', scheme(entry('App', 'App.app'), config='Debug'))
        self.assertEqual(choice('Debug'), (('App', False), 'flb: the scheme App has no scripts for a build, others that start this app have: Alpha, Beta, Gamma. --scheme NAME builds by one of them\n'))

    def test_a_scheme_that_nobody_can_read_stops_no_build(self):
        self.shared('App', scheme(entry('App', 'App.app'), before=script('a')))
        self.shared('Broken', '<Scheme><BuildAction>')
        schemes.once.cache_clear()
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(schemes.for_app(self.path, 'App'), ('App', True))
        self.assertRegex(said.getvalue(), r'flb: warning: the scheme \S+Broken\.xcscheme cannot be read: .*; it is passed over\n')

    def test_the_note_about_a_target_stops_no_build(self):
        self.shared('Alpha', scheme(entry('App', 'App.app'), before=script('a')))
        broken = self.file('App.xcworkspace/contents.xcworkspacedata', '<Workspace').parent
        schemes.once.cache_clear()
        with contextlib.redirect_stderr(io.StringIO()) as said:
            for path in (self.path, str(broken)):
                schemes.without(path, 'App', 'Debug')
        self.assertEqual(said.getvalue(), 'flb: --target App builds without the scripts of the scheme Alpha, which starts this app. --scheme Alpha builds with them\n')

    def test_the_configuration_of_a_scheme_by_its_folder(self):
        self.shared('App', scheme(''))
        self.assertEqual([schemes.configured(one, 'App') for one in (self.path, self.dir)], ['Beta'] * 2)
        os.renames(self.path, self.dir / 'native/ios/App.xcodeproj')
        self.assertEqual((schemes.configured(self.dir / 'native', 'App'), schemes.configured(self.dir / 'native', 'Other'), schemes.configured(self.dir, 'App')), ('Beta', None, None))

    def test_what_a_script_leaves_running_holds_no_build(self):
        """A server for the tests, for example. It has no pipe of the build's open"""
        self.shared('App', scheme(entry('App', 'App.app'), before=script('sleep 30 &amp; echo $! &gt; id.txt')))
        code = ('import os, sys; sys.path.insert(0, %r); import schemes; schemes.find(%r, "App").run_actions("Pre", None, dict(PATH=os.environ["PATH"]), %r)' % (str(ROOT / 'swb'), self.path, str(self.dir / 'scripts')))
        done = subprocess.run([sys.executable, '-B', '-c', code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
        os.kill(int((self.dir / 'scripts/id.txt').read_text()), 15)
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_what_a_script_sees(self):
        """With a target the settings of that one. Without, or with one that is gone, the name of the scheme and the workspace, which each project has, and nothing else: so Xcode 27.3 does it."""
        target = script('echo $SCHEME_NAME $WORKSPACE_PATH ${ACTION-none} ${SRCROOT-none} &gt;&gt; out.txt').replace('/></ExecutionAction>', '><EnvironmentBuildable>%s</EnvironmentBuildable></ActionContent></ExecutionAction>')
        self.shared('App', scheme(entry('App', 'App.app'), before=target % reference('App', 'App.app') + target % reference('Gone', 'Gone.app') + script('echo $SCHEME_NAME $WORKSPACE_PATH ${ACTION-none} ${SRCROOT-none} &gt;&gt; out.txt')))
        with contextlib.redirect_stderr(io.StringIO()):
            schemes.find(self.path, 'App').run_actions('Pre', lambda project, identity, name: {'SRCROOT': '/src', 'ACTION': 'other'} if name == 'App' else {}, {'PATH': os.environ['PATH']}, self.dir / 'scripts')
        place = 'App %s/project.xcworkspace ' % self.path
        self.assertEqual((self.dir / 'scripts/out.txt').read_text().splitlines(), [place + 'build /src', place + 'none none', place + 'none none'])

    def test_the_scripts(self):
        def run(before, place='App.xcodeproj/xcshareddata/xcschemes'):
            self.shared('App', scheme(entry('App', 'App.app'), before=before), place)
            with open(self.dir / 'said', 'w') as said, contextlib.redirect_stderr(said):
                self.well = schemes.find(self.path, 'App').run_actions('Pre', None, {'PATH': os.environ['PATH']}, self.dir / 'scripts')
            return (self.dir / 'said').read_text()
        out = self.dir / 'scripts/out.txt'
        self.assertNotIn('error', run(script('echo $SCHEME_NAME ${ACTION-none} &gt; out.txt')))
        self.assertEqual((self.well, out.read_text()), (True, 'App none\n'), 'a script begins in a folder for temporary files, as with Xcode')
        said = run(script('exit 3') + script('echo later &gt; out.txt'))
        self.assertEqual((self.well, out.read_text()), (False, 'later\n'), 'the others run all the same')
        def errors(said): return [one['message'] for one in map(json.loads, (line for line in said.splitlines() if line.startswith('{'))) if one['kind'] == 'error']
        self.assertEqual(errors(said), ['the pre-action "Own" of the scheme App ended with status 3, so the whole has failed, as with Xcode'])
        said = run(script('echo one; nosuch 2&gt;&amp;1; exit 3'))
        self.assertRegex(errors(said)[0], r'as with Xcode\n  one\n  \S+pre-0\.sh: line 1: nosuch: command not found$')
        self.assertIn('one\n', said.partition('{')[0], 'the log has all of it')
        run(script('import os; open(&quot;out.txt&quot;, &quot;w&quot;).write(os.environ[&quot;SCHEME_NAME&quot;])', 'shellToInvoke="/usr/bin/env python3"'))
        self.assertEqual(out.read_text(), 'App')
        self.assertRegex(errors(run(script('a', 'shellToInvoke="/no/such/shell"')))[0], '^the pre-action "Own" of the scheme App could not start: ')
        self.assertFalse(self.well)
        self.assertIn('is no script (SendEmailAction) and is left out', run(script('a', kind='Xcode.IDEStandardExecutionActionsCore.ExecutionActionType.SendEmailAction')))
        os.unlink(self.dir / 'App.xcodeproj/xcshareddata/xcschemes/App.xcscheme')
        self.assertIn("is one person's own and not shared, so its scripts for the build do not run", run(script('rm out.txt'), 'App.xcodeproj/xcuserdata/me.xcuserdatad/xcschemes'))
        self.assertTrue(out.exists())


class Selected(Case):
    """swb/project.py: the targets of a scheme among those of the project as swift-build has it"""
    def objects(self, *projects):
        found = []
        for path, package, names in projects:
            targets = [{'type': 'target', 'signature': path + name, 'contents': {'guid': identity, 'name': name}} for name, identity in names.items()]
            found += [{'type': 'project', 'contents': {'path': path, 'projectIsPackage': package, 'targets': [one['signature'] for one in targets]}}, *targets]
        return found

    def test_by_project_and_identifier(self):
        objects = self.objects(('/a/A.xcodeproj', 'false', {'App': 'T1', 'Kit': 'T2'}), ('/a/B.xcodeproj', 'false', {'App': 'T1-B', 'New name': 'T3'}), ('/a/Pack', 'true', {'Alamo': 'S1', 'App': 'S2'}))

        def asked(*wanted, products=()):
            found, left = project.selected(objects, dict(products), [dict(zip(('project', 'identity', 'name'), one)) for one in wanted])
            return [one['guid'] for one in found], left
        self.assertEqual(asked(('/a/B.xcodeproj', 'T1', 'App'), ('/a/A.xcodeproj', 'T1', 'App')), (['T1-B', 'T1'], []), 'a target of one identifier in two projects')
        self.assertEqual(asked(('/a/B.xcodeproj', 'T3', 'Old name')), (['T3'], []), 'a scheme keeps the name that a target had')
        self.assertEqual(asked(('/a/A.xcodeproj', 'T9', 'Mac'), (None, '', 'Kit'), (None, '', 'Kit')), (['T2'], ['Mac']))
        self.assertEqual(asked((None, 'Alamo', 'Alamo'), (None, '', 'Lib'), products={'Lib': 'PRODUCT-Lib'}), (['S1'], ['Lib']))


if __name__ == '__main__':
    unittest.main()
