"""agent-loop lane, round 2 item 3: `frostline dev` and `frostline project status`. The device verbs are a fake (what the installed client would
answer to apps, status, add, up and recipe); the services are real supervised processes. Held: the order of the stages, what is skipped
when already satisfied, what dev refuses and before it starts anything, how a stage that fails is reported and that what started stays up,
that `build:` runs only with --build, and that project status changes nothing.
Run: python3 -m unittest canon/stack/tools/tests/test_dev.py"""
from _scratch import scratch_dir
import importlib.util
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-dev-'))
sys.dont_write_bytecode = True
_argv = sys.argv
sys.argv = ['frostline']
import frostline_dev as DV       # noqa: E402
import frostline_project as P    # noqa: E402
import frostline_svc as S        # noqa: E402

_UMASK = []


def setUpModule():
    # dev refuses a project file others can change (frostline_project.unsafe_project_file). The fixtures here are written with the
    # process umask, and Ubuntu gives a user with a group of its own 002: on such a box 13 of these tests met that refusal instead of
    # their subject (canon, 4.37.8.4, the main lab's tree). The refusal has its own tests, which set the modes they mean.
    _UMASK.append(os.umask(0o022))


def tearDownModule():
    os.umask(_UMASK.pop())
sys.argv = _argv
_cspec = importlib.util.spec_from_file_location('frostline_client_dev', TOOLS_DIR / 'frostline_client_main.py')
FCL = importlib.util.module_from_spec(_cspec)
_cspec.loader.exec_module(FCL)


class FakeBox:
    """what `frostline apps|status|add|up|recipe` answer, and a record of what was asked"""
    def __init__(self):
        self.calls, self.apps, self.session, self.recipe = [], {}, None, (0, {'ok': True, 'recipe': {'name': 'r'}})
        self.up_result = None
        self.add_rc = 0

    def __call__(self, args):
        self.calls.append(list(args))
        v = args[0]
        if v == 'apps':
            return 0, {'ok': True, 'apps': [{'name': n, 'bundle_id': b} for n, b in self.apps.items()]}
        if v == 'status':
            return (0, dict(self.session, state='ready')) if self.session else (3, {'ok': False, 'error': 'no-session'})
        if v == 'add':
            if self.add_rc:
                return self.add_rc, {'ok': False, 'message': 'add refused', 'next': 'frostline help add'}
            self.apps[args[args.index('--name') + 1]] = 'com.x.app'
            return 0, {'ok': True}
        if v == 'up':
            if self.up_result:
                return self.up_result
            self.session = {'app': {'bundle_id': self.apps.get(args[1].split('/')[-1]), 'display': args[1]}, 'remaining_s': 900}
            return 0, {'ok': True, 'state': 'ready'}
        if args[:2] == ['net', 'probe']:
            return 0, {'ok': True, 'http_status': 200}
        if v == 'recipe':
            return self.recipe
        raise AssertionError('unexpected call %s' % args)

    def verbs(self):
        return [c[0] for c in self.calls]


class Base(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(prefix='fl-dev-p-')).resolve()
        self.repo = self.d / 'repo'
        (self.repo / '.frostline' / 'recipes').mkdir(parents=True)
        (self.repo / '.frostline' / 'recipes' / 'open.yaml').write_text('# open it\nappId: x\n---\n- assertVisible: a\n')
        (self.repo / 'build' / 'MyApp.app').mkdir(parents=True)
        (self.repo / 'build' / 'MyApp.app' / 'MyApp').write_text('binary v1')
        env = mock.patch.dict(os.environ, {'HOME': str(self.d / 'home'), 'XDG_STATE_HOME': str(self.d / 'state')})
        env.start()
        self.addCleanup(env.stop)
        (self.d / 'home').mkdir()
        self.addCleanup(self.stop_all)
        self.box = FakeBox()

    def stop_all(self):
        for n in S.names():
            try:
                S.stop(n)
            except Exception:   # noqa: BLE001
                pass

    def project(self, text):
        (self.repo / '.frostline' / 'project.yaml').write_text(text)
        return P.summary(self.repo, home=self.d / 'home')

    def dev(self, text, **kw):
        return DV.dev(self.project(text), self.box, **kw)

    def names(self, out):
        return [s['stage'] for s in out['stages']]


FULL = """app: MyApp
bundle: build/MyApp.app
default_recipe: open
services:
  backend:
    run: sh -c "echo backend up; sleep 61"
    ready: log:backend up
    ttl: 120
"""


class Dev(Base):
    def test_a_fresh_session_goes_project_device_bundle_services_app_recipe_in_that_order(self):
        rc, out = self.dev(FULL)
        self.assertEqual((rc, out['ok']), (0, True), out)
        self.assertEqual(self.names(out), ['project', 'device', 'build', 'bundle', 'service backend', 'app', 'recipe'])
        verbs = self.box.verbs()
        self.assertLess(verbs.index('add'), verbs.index('up'))
        self.assertLess(verbs.index('up'), verbs.index('recipe'))
        add = next(c for c in self.box.calls if c[0] == 'add')
        self.assertEqual(add, ['add', str(self.repo / 'build' / 'MyApp.app'), '--name', 'MyApp'])
        self.assertEqual(S.current('backend')['state'], 'ready')   # the service was up before the app was asked to start
        self.assertEqual([j['name'] for j in out['running']['services']], ['backend'])
        self.assertTrue(out['running']['device']['up'])
        self.assertEqual(next(s for s in out['stages'] if s['stage'] == 'build')['skipped'], True)

    def test_a_second_call_skips_what_is_already_satisfied_and_runs_the_recipe_again(self):
        self.dev(FULL)
        self.box.calls.clear()
        rc, out = self.dev(FULL)
        self.assertEqual(rc, 0)
        skipped = {s['stage']: s.get('skipped', False) for s in out['stages']}
        self.assertEqual(skipped, {'project': False, 'device': True, 'build': True, 'bundle': True, 'service backend': True, 'app': True, 'recipe': False})
        self.assertNotIn('add', self.box.verbs())
        self.assertNotIn('up', self.box.verbs())
        self.assertEqual(self.box.verbs().count('recipe'), 1)

    def test_a_changed_bundle_is_added_again_when_no_device_is_up_and_refused_when_one_is(self):
        self.dev(FULL)
        self.box.session = None
        (self.repo / 'build' / 'MyApp.app' / 'MyApp').write_text('binary v2, longer')
        self.box.calls.clear()
        rc, out = self.dev(FULL)
        self.assertIn('add', self.box.verbs())
        self.assertIn('changed since the last add', next(s for s in out['stages'] if s['stage'] == 'bundle')['detail'])
        (self.repo / 'build' / 'MyApp.app' / 'MyApp').write_text('binary v3, longer still')
        self.box.calls.clear()
        rc, out = self.dev(FULL)   # the app is up now (the second run started it)
        self.assertEqual((rc, out['error'], out['stopped_at']), (2, 'usage', 'bundle'))
        self.assertIn('does not replace a running build', out['message'])
        self.assertNotIn('add', self.box.verbs())

    def test_dev_refuses_before_starting_anything(self):
        for text, stage, word in (('bundle: build/MyApp.app\n', 'project', 'no `app:`'),
                                  ('app: MyApp\nbundle: ../out.app\n', 'project', 'problems')):
            rc, out = self.dev(text)
            self.assertEqual((rc, out['stopped_at']), (2, stage), text)
            self.assertIn(word, out['message'])
        rc, out = self.dev('app: MyApp\n')   # not added, no bundle
        self.assertEqual((rc, out['stopped_at']), (2, 'bundle'))
        self.assertIn('names no bundle', out['message'])
        rc, out = self.dev('app: MyApp\nbundle: build/Missing.app\n')
        self.assertEqual(out['stopped_at'], 'bundle')
        self.assertIn('does not exist', out['message'])
        rc, out = self.dev('app: MyApp\nbundle: build/MyApp.app\n', build=True)
        self.assertEqual((rc, out['stopped_at']), (2, 'build'))
        self.assertIn('no `build:`', out['message'])
        self.box.apps['MyApp'] = 'com.x.app'
        self.box.session = {'app': {'bundle_id': 'com.other', 'display': 'Other'}}
        rc, out = self.dev(FULL)
        self.assertEqual((rc, out['stopped_at']), (2, 'device'))
        self.assertIn('never stops what you started', out['message'])
        self.assertEqual(out['next'], 'frostline down   (then frostline dev)')
        self.assertEqual(S.names(), [])
        self.assertNotIn('add', self.box.verbs())
        rc, out = DV.dev(None, self.box)
        self.assertEqual((rc, out['error']), (2, 'no-project'))

    def test_a_bundle_that_leaves_the_project_is_refused(self):
        sm = self.project('app: MyApp\n')
        (self.d / 'outside.app').mkdir()
        (self.repo / 'link.app').symlink_to(self.d / 'outside.app')
        for rel in ('../outside.app', 'link.app', '/etc'):
            sm2 = dict(sm, settings={'app': 'MyApp', 'bundle': rel})
            rc, out = DV.dev(sm2, self.box)
            self.assertEqual((rc, out['stopped_at']), (2, 'bundle'), rel)
            self.assertIn('outside the project', out['message'])
        self.assertNotIn('add', self.box.verbs())

    def test_the_build_command_runs_only_with_build_and_as_the_projects_own(self):
        text = 'app: MyApp\nbundle: out/MyApp.zip\nbuild: sh -c "mkdir -p out && echo zip > out/MyApp.zip && echo built"\n'
        rc, out = self.dev(text)   # no --build, no bundle, not added
        self.assertEqual(out['stopped_at'], 'bundle')
        self.assertFalse((self.repo / 'out').exists())
        self.assertEqual(S.names(), [])
        rc, out = self.dev(text, build=True)
        self.assertEqual((rc, out['ok']), (0, True), out)
        self.assertEqual(self.names(out)[:4], ['project', 'device', 'build', 'bundle'])
        self.assertIn('ran `sh -c', next(s for s in out['stages'] if s['stage'] == 'build')['detail'])
        self.assertTrue((self.repo / 'out' / 'MyApp.zip').exists())
        self.assertEqual(S.current('dev-build')['tail'], ['built'])
        self.assertEqual(next(c for c in self.box.calls if c[0] == 'add')[1], str(self.repo / 'out' / 'MyApp.zip'))

    def test_a_failing_build_stops_there_with_its_output(self):
        rc, out = self.dev('app: MyApp\nbundle: build/MyApp.app\nbuild: sh -c "echo compiling; echo oops >&2; exit 4"\n', build=True)
        self.assertEqual((rc, out['ok'], out['stopped_at'], out['error']), (23, False, 'build', 'dev-partial'))
        self.assertEqual(out['stage_exit'], 1)
        self.assertEqual(out['stages'][-1]['tail'], ['compiling', 'oops'])
        self.assertNotIn('add', self.box.verbs())
        self.assertEqual(out['next'], 'frostline job logs dev-build')

    def test_a_build_that_takes_too_long_is_stopped(self):
        rc, out = self.dev('app: MyApp\nbundle: build/MyApp.app\nbuild: sleep 63401\n', build=True, build_timeout=1)
        self.assertEqual(out['stopped_at'], 'build')
        self.assertIn('did not finish in 1 s', out['stages'][-1]['detail'])
        self.assertEqual(S.current('dev-build')['state'], 'stopped')


class Partial(Base):
    TWO = FULL + "  broken:\n    run: sh -c \"echo boom; exit 3\"\n    ready: log:never\n"

    def test_a_service_that_does_not_come_up_stops_dev_before_the_app_and_leaves_the_first_one_running(self):
        rc, out = self.dev(self.TWO)
        self.assertEqual((rc, out['ok'], out['error'], out['stopped_at']), (23, False, 'dev-partial', 'service broken'))
        failed = out['stages'][-1]
        self.assertEqual((failed['stage'], failed['ok'], failed['tail']), ('service broken', False, ['boom']))
        self.assertEqual([j['name'] for j in out['running']['services']], ['backend'])   # left running: the evidence, and a rerun skips it
        self.assertNotIn('up', self.box.verbs())
        self.assertEqual(out['next'], 'frostline svc logs broken')
        text = '\n'.join(DV.lines_of(out))
        self.assertIn('stopped at service broken. Still running: backend; no device', text)
        self.assertIn('to stop them: frostline svc down --all; frostline down', text)

    def test_the_services_commands_are_shown_before_they_start_and_in_the_result(self):
        self.box.apps['MyApp'] = 'com.x.app'
        said = []

        def say(line):
            said.append((line, S.names()))   # what was running when it was said
        rc, out = self.dev(FULL, say=say)
        self.assertEqual(rc, 0)
        (line, running), (recipe_line, _) = said
        self.assertIn('frostline recipe', recipe_line)
        self.assertIn('starting service backend: sh -c "echo backend up; sleep 61"', line)
        self.assertEqual(running, [])   # said before the command started
        stage = next(s for s in out['stages'] if s['stage'] == 'service backend')
        self.assertEqual(stage['command'], 'sh -c "echo backend up; sleep 61"')
        self.assertEqual(stage['cwd'], str(self.repo.resolve()))
        self.assertIn('$ sh -c "echo backend up; sleep 61"', '\n'.join(DV.lines_of(out)))

    def test_a_project_file_that_is_not_yours_or_that_others_can_change_starts_no_service(self):
        self.box.apps['MyApp'] = 'com.x.app'
        pf = self.repo / '.frostline' / 'project.yaml'
        self.project(FULL)
        for what, arrange in (('group', lambda: os.chmod(pf, 0o664)), ('world', lambda: os.chmod(pf, 0o666)),
                              ('folder', lambda: (os.chmod(pf, 0o644), os.chmod(pf.parent, 0o777)))):
            arrange()
            rc, out = DV.dev(P.summary(self.repo, home=self.d / 'home'), self.box)
            self.assertEqual((rc, out['stopped_at'], out['error']), (2, 'project', 'usage'), what)
            self.assertIn('dev will not start the services', out['message'])
            self.assertIn('can be changed by others', out['message'])
            self.assertEqual(S.names(), [], what)   # nothing started, and the device was only asked its state
            self.assertEqual(set(self.box.verbs()) - {'status'}, set(), what)
            self.box.calls.clear()
            os.chmod(pf, 0o644)
            os.chmod(pf.parent, 0o755)
        sm = P.summary(self.repo, home=self.d / 'home')
        with mock.patch.object(P.os, 'getuid', return_value=os.getuid() + 1):
            rc, out = DV.dev(sm, self.box)
        self.assertEqual((rc, out['stopped_at']), (2, 'project'))
        self.assertIn('is not yours', out['message'])
        self.assertEqual((S.names(), set(self.box.verbs()) - {'status'}), ([], set()))
        rc, out = DV.dev(P.summary(self.repo, home=self.d / 'home'), self.box, dry_run=True)   # listing what it would do is allowed
        self.assertEqual(rc, 0)
        os.chmod(pf, 0o666)
        rc, out = DV.dev(self.project('app: MyApp\nbundle: build/MyApp.app\n'), self.box)   # no services: the file is no risk
        os.chmod(pf, 0o644)
        self.assertNotEqual(out.get('stopped_at'), 'project')

    def test_a_recipe_that_no_longer_matches_leaves_the_app_up_and_reports_the_step(self):
        self.box.recipe = (11, {'ok': False, 'message': 'recipe open: step 2 (tapOn) no longer matches', 'next': 'edit step 2',
                               'recipe': {'step': '2', 'command': 'tapOn', 'expected': {'command': 'tapOn', 'target': {'text': 'X'}},
                                          'actual': {'visible': ['A', 'B']}, 'screenshot': '/s.png'}})
        rc, out = self.dev(FULL)
        self.assertEqual((rc, out['stopped_at'], out['stage_exit']), (23, 'recipe', 11))   # r25 T5
        last = out['stages'][-1]
        self.assertEqual((last['step'], last['command'], last['actual']), ('2', 'tapOn', {'visible': ['A', 'B']}))
        self.assertTrue(out['running']['device']['up'])
        self.assertIn('expected:', '\n'.join(DV.lines_of(out)))
        self.box.recipe = (0, {'ok': True})   # fixed: the next dev skips everything done and runs the recipe
        self.box.calls.clear()
        rc, out = DV.dev(self.project(FULL), self.box)
        self.assertEqual(rc, 0)
        self.assertNotIn('up', self.box.verbs())

    def test_an_app_that_does_not_start_is_reported_with_the_ups_own_next(self):
        self.box.up_result = (4, {'ok': False, 'message': 'launch failed', 'next': 'frostline doctor --last'})
        rc, out = self.dev(FULL)
        self.assertEqual((rc, out['stopped_at'], out['next'], out['stage_exit']), (23, 'app', 'frostline doctor --last', 4))   # r25 T5: one status per class; the stage's own is stage_exit
        self.assertEqual(S.current('backend')['state'], 'ready')

    def test_dev_never_takes_over_a_service_it_did_not_start(self):
        S.start('backend', ['sleep', '63402'])
        rc, out = self.dev(FULL)
        self.assertEqual((rc, out['stopped_at']), (2, 'service backend'))
        self.assertIn('another command', out['message'])
        self.assertIn('svc down backend', out['next'])
        self.assertNotIn('up', self.box.verbs())

    def test_a_service_already_running_the_same_command_is_kept(self):
        S.start('backend', ['sh', '-c', 'echo backend up; sleep 61'], ready='log:backend up')
        rc, out = self.dev(FULL)
        self.assertEqual(rc, 0)
        self.assertTrue(next(s for s in out['stages'] if s['stage'] == 'service backend')['skipped'])

    def test_no_recipe_and_an_explicit_recipe(self):
        rc, out = self.dev(FULL, no_recipe=True)
        self.assertNotIn('recipe', self.box.verbs())
        self.assertEqual(out['stages'][-1]['detail'], 'none asked for')
        rc, out = self.dev(FULL, recipe='other')
        self.assertEqual(next(c for c in self.box.calls if c[0] == 'recipe'), ['recipe', 'other'])

    def test_dry_run_says_what_it_would_do_and_does_nothing(self):
        rc, out = self.dev(FULL, dry_run=True)
        self.assertEqual((rc, out['action']), (0, 'dry-run'))
        self.assertEqual(out['would'][1:], ['add build/MyApp.app as MyApp (not added yet)', 'service backend: start `sh -c "echo backend up; sleep 61"`, ready log:backend up',
                                            'up MyApp', 'recipe open'])
        self.assertEqual(self.box.verbs(), ['apps', 'status'])   # only the two reads
        self.assertEqual(S.names(), [])
        self.assertIn('nothing was done', '\n'.join(DV.lines_of(out)))


class Status(Base):
    def test_project_status_tells_what_exists_what_is_missing_and_what_to_run_next(self):
        out = DV.project_status(self.project(FULL), self.box)
        checks = {c['check']: c for c in out['checks']}
        self.assertEqual(list(checks)[:3], ['project file', 'app', 'bundle'])
        self.assertFalse(checks['app']['ok'])
        self.assertEqual(checks['app']['next'], 'frostline dev')
        self.assertFalse(checks['service backend']['ok'])
        self.assertFalse(checks['device']['ok'])
        self.assertEqual((out['ok'], out['ready'], out['next']), (True, False, 'frostline dev'))
        self.assertEqual(self.box.verbs(), ['apps', 'status'])   # reads only
        self.assertEqual(S.names(), [])
        rc, done = self.dev(FULL)
        out = DV.project_status(self.project(FULL), self.box)
        self.assertTrue(out['ready'], [c for c in out['checks'] if not c['ok']])
        self.assertEqual(out['next'], 'frostline look')
        text = '\n'.join(DV.status_lines(out))
        self.assertIn('+  app', text)
        self.assertIn('service backend', text)

    def test_the_build_command_is_shown_and_not_run(self):
        out = DV.project_status(self.project('app: MyApp\nbundle: out/X.app\nbuild: sh -c "touch %s"\n' % (self.d / 'ran')), self.box)
        self.assertFalse((self.d / 'ran').exists())
        build = next(c for c in out['checks'] if c['check'] == 'build')
        self.assertIn('shown, not run', build['detail'])
        self.assertEqual(next(c for c in out['checks'] if c['check'] == 'bundle')['next'], 'frostline dev --build')

    def test_no_project_and_a_wrong_default_recipe_are_said(self):
        out = DV.project_status(None, self.box)
        self.assertEqual((out['ok'], out['error']), (False, 'no-project'))
        out = DV.project_status(self.project('app: MyApp\ndefault_recipe: nope\n'), self.box)
        recipes = next(c for c in out['checks'] if c['check'] == 'recipes')
        self.assertFalse(recipes['ok'])
        self.assertIn('default_recipe nope does not exist', recipes['detail'])

    def test_a_device_up_on_another_app_is_a_failing_check_with_the_down_line(self):
        self.box.apps['MyApp'] = 'com.x.app'
        self.box.session = {'app': {'bundle_id': 'com.other', 'display': 'Other'}}
        out = DV.project_status(self.project('app: MyApp\n'), self.box)
        device = next(c for c in out['checks'] if c['check'] == 'device')
        self.assertFalse(device['ok'])
        self.assertEqual(device['next'], 'a device is up on another app: frostline down')


class Pieces(unittest.TestCase):
    def test_the_project_file_reads_bundle_and_build_and_refuses_bad_ones(self):
        d = Path(scratch_dir(prefix='fl-dev-f-')).resolve()
        (d / '.frostline').mkdir()
        f = d / '.frostline' / 'project.yaml'
        f.write_text('app: A\nbundle: build/A.app\nbuild: ./make.sh "two words" --flag\n')
        self.assertEqual(P.read_project_file(d), ({'app': 'A', 'bundle': 'build/A.app', 'build': './make.sh "two words" --flag'}, []))
        for text in ('bundle: /abs/A.app\n', 'bundle: ../A.app\n', 'bundle: A.txt\n', 'build:\n', 'build: ' + 'x' * 401 + '\n'):
            f.write_text(text)
            self.assertTrue(P.read_project_file(d)[1], text)

    def test_the_fingerprint_follows_the_files_and_not_links(self):
        d = Path(scratch_dir(prefix='fl-dev-fp-')).resolve()
        (d / 'B.app').mkdir()
        (d / 'B.app' / 'x').write_text('1')
        a = DV.fingerprint(d / 'B.app')
        (d / 'B.app' / 'x').write_text('22')
        b = DV.fingerprint(d / 'B.app')
        self.assertNotEqual(a, b)
        (d / 'out').mkdir()
        (d / 'out' / 'big').write_text('x' * 10)
        (d / 'B.app' / 'link').symlink_to(d / 'out')
        DV.fingerprint(d / 'B.app')   # a link to a folder is not walked into
        self.assertEqual(len(a), 16)


class Client(Base):
    def run_client(self, argv, json_out=True, state=None):
        out = io.StringIO()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, os.getcwd())
        with redirect_stdout(out), mock.patch.object(FCL, '_self_cli', self.box):
            rc = FCL.dev_as_caller(argv, json_out, False)
        return rc, out.getvalue()

    def test_dev_and_project_through_the_client_in_json_and_text(self):
        self.project(FULL)
        rc, out = self.run_client(['dev', '--dry-run'])
        o = json.loads(out)
        self.assertEqual((rc, o['cmd'], o['action']), (0, 'dev', 'dry-run'))
        rc, out = self.run_client(['project', 'status'], json_out=False)
        self.assertIn('project %s' % self.repo, out)
        self.assertIn('!  app', out)
        rc, out = self.run_client(['dev', '--no-recipe', '--minutes', '30'])
        self.assertEqual((rc, json.loads(out)['ok']), (0, True))
        self.assertEqual(next(c for c in self.box.calls if c[0] == 'up')[-2:], ['--minutes', '30'])

    def test_deprecated_dev_paths_warn_on_stderr(self) -> None:
        self.project("""app: MyApp
bundle: build/MyApp.app
backend_env: API_URL
backend_preflight: http://127.0.0.1:8080
prepare:
  - run: ["true"]
""")
        warning = io.StringIO()
        with redirect_stderr(warning):
            rc, out = self.run_client(['dev', '--dry-run', '--backend=http://127.0.0.1:8080'])
        self.assertEqual((rc, json.loads(out)['ok']), (0, True))
        for subject, replacement in (
            ('dev --backend', 'frostline forward PORT'),
            ('project backend keys', 'frostline forward PORT'),
            ('project prepare', 'frostline add PATH'),
        ):
            with self.subTest(subject=subject):
                lines = [line for line in warning.getvalue().splitlines() if f'{subject} is deprecated' in line or
                         f'{subject} are deprecated' in line]
                self.assertEqual(len(lines), 1)
                self.assertIn(replacement, lines[0])

    def test_source_ref_warning_names_local_build_and_upload(self) -> None:
        warning = io.StringIO()
        with redirect_stderr(warning):
            rc, out = self.run_client(['dev', '--repo=unused-without-ref'])
        self.assertEqual((rc, json.loads(out)['error']), (2, 'source'))
        self.assertIn('dev --repo/--ref is deprecated', warning.getvalue())
        self.assertIn('frostline add PATH', warning.getvalue())

    def test_launch_options_reach_up_and_appear_in_the_plan(self):
        self.project('app: MyApp\n')
        self.box.apps['MyApp'] = 'com.x.app'
        options = ['--variant', 'alertallow', '--time-scale', '4',
                   '--device-time', '2026-11-19T09:41:00Z', '--status-bar-941']
        expected = ['--variant=alertallow', '--time-scale=4',
                    '--device-time=2026-11-19T09:41:00Z', '--status-bar-941']
        rc, plan = self.run_client(['dev', '--dry-run', *options])
        self.assertEqual(rc, 0, plan)
        self.assertIn('up MyApp ' + ' '.join(expected), json.loads(plan)['would'])
        self.assertNotIn('up', self.box.verbs())
        rc, launched = self.run_client(['dev', *options])
        self.assertEqual(rc, 0, launched)
        self.assertIn(['up', 'MyApp', *expected], self.box.calls)
        rc, refused = self.run_client(['dev', '--metro'])
        self.assertEqual(rc, 2)
        self.assertIn('--metro', json.loads(refused)['message'])

    def test_launch_refusal_names_the_option_and_has_no_side_effects(self):
        self.project(FULL)
        for argv, expected in ((['--unknown=whatever'], '--unknown'), (['--metro=no'], '--metro'),
                               (['--variant', '--metro'], '--variant')):
            rc, out = self.run_client(['dev', *argv])
            self.assertEqual(rc, 2)
            self.assertIn(expected, json.loads(out)['message'])
        self.assertEqual(self.box.calls, [])


    def test_bad_options_and_the_service_account_are_refused(self):
        self.project(FULL)
        for argv in (['dev', '--nope'], ['dev', '--minutes', 'x'], ['project', 'delete']):
            rc, out = self.run_client(argv)
            self.assertEqual((rc, json.loads(out)['error']), (2, 'usage'), argv)
        import pwd
        record = self.d / 'user'
        record.write_text(pwd.getpwuid(os.getuid()).pw_name)
        with mock.patch.object(S, 'ACCOUNT_FILE', str(record)):
            rc, out = self.run_client(['dev'])
        self.assertEqual(rc, 2)
        self.assertIn('service account', json.loads(out)['message'])
        self.assertEqual(S.names(), [])


if __name__ == '__main__':
    unittest.main()
