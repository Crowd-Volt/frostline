"""agent-loop lane, item 2: `frostline recipe list` and `frostline recipe NAME`, the minimal project file, and MCP `flow` with
`recipe`. The flow runner itself is not run here (its answers are canned); what is held is how a name is found, what is passed
to `flow`, what a failure says (step, expected, on screen, file to edit), and that nothing else about the answer changes.
Run: python3 -m unittest canon/stack/tools/tests/test_recipes.py"""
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
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-rec-'))
sys.dont_write_bytecode = True
_argv = sys.argv
sys.argv = ['frostline']
import frostline_mcp as M          # noqa: E402
import frostline_mcp_member as MM  # noqa: E402
import frostline_project as P      # noqa: E402
import frostline_recipes as RC     # noqa: E402
sys.argv = _argv
_cspec = importlib.util.spec_from_file_location('frostline_client_rec', TOOLS_DIR / 'frostline_client_main.py')
FCL = importlib.util.module_from_spec(_cspec)
_cspec.loader.exec_module(FCL)

FAILED = {'ok': False, 'cmd': 'flow', 'error': 'flow-failed', 'message': "step 2 (tapOn) failed: no visible element matches {'text': 'Server nickname'} within 10 s",
          'failure': {'step': '2', 'cmd': 'tapOn', 'error': 'no visible element matches', 'screenshot': '/home/me/flow-failure-1.png'},
          'passed': 1, 'failed': 1, 'visible': ['Address', 'Address', 'Code', 'Pairing code', 'Back'],
          'steps': [{'n': '1', 'cmd': 'tapOn', 'arg': {'text': 'Add environment'}, 'status': 'passed'},
                    {'n': '2', 'cmd': 'tapOn', 'arg': {'text': 'Server nickname'}, 'status': 'failed'}]}
PASSED = {'ok': True, 'cmd': 'flow', 'passed': 2, 'failed': 0, 'flow_s': 2.8, 'steps': []}


def write(folder, name, text):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)


class Project(unittest.TestCase):
    def setUp(self):
        self.root = Path(scratch_dir(prefix='fl-rec-p-')).resolve()
        self.repo = self.root / 'repo'
        self.home = self.root / 'home'
        self.home.mkdir()
        self.rec = self.repo / '.frostline' / 'recipes'
        write(self.rec, 'open-add.yaml', '# open the Add environment screen\nappId: x\n---\n- tapOn: a\n')
        write(self.rec, 'say.yaml', '# say something\n')

    def sm(self):
        return P.summary(self.repo, home=self.home)

    def test_the_project_file_is_flat_bounded_and_ignores_what_it_does_not_know(self):
        write(self.repo / '.frostline', 'project.yaml', '# the project\napp: T3Code   # the added app\ndefault_recipe: "open-add"\ncolour: red\n')
        self.assertEqual(self.sm()['settings'], {'app': 'T3Code', 'default_recipe': 'open-add'})
        self.assertEqual(P.public(self.sm())['project_file'], {'app': 'T3Code', 'default_recipe': 'open-add'})

    def test_a_bad_project_file_is_a_problem_not_a_crash(self):
        f = self.repo / '.frostline' / 'project.yaml'
        write(self.repo / '.frostline', 'project.yaml', 'app: ../../etc\nnot a line\ndefault_recipe: bad name\n')
        settings, problems = P.read_project_file(self.repo)
        self.assertEqual(settings, {})
        self.assertEqual(len(problems), 3)
        f.write_text('app: ' + 'x' * P.MAX_PROJECT_BYTES)
        self.assertIn('larger', P.read_project_file(self.repo)[1][0])
        f.unlink()
        f.symlink_to(self.root / 'elsewhere')
        self.assertEqual(P.read_project_file(self.repo)[0], {})
        self.assertEqual(P.read_project_file(self.repo, uid=os.getuid() + 99)[0], {})

    def test_list_names_every_recipe_the_default_and_what_to_run(self):
        write(self.repo / '.frostline', 'project.yaml', 'app: T3Code\ndefault_recipe: say\n')
        out = RC.listing(self.sm())
        self.assertEqual([r['name'] for r in out['recipes']], ['open-add', 'say'])
        self.assertEqual((out['ok'], out['next'], out['project_file']['app']), (True, 'frostline recipe say', 'T3Code'))
        text = '\n'.join(RC.listing_lines(out))
        self.assertIn('open-add  open the Add environment screen', text)
        self.assertIn('project file: app=T3Code, default_recipe=say', text)

    def test_list_with_nothing_says_where_recipes_go(self):
        out = RC.listing(None)
        self.assertEqual((out['recipes'], out['next']), ([], 'frostline help loop'))
        self.assertIn('.frostline/recipes/NAME.yaml', out['message'])

    def test_a_name_that_is_not_there_lists_what_is_and_suggests_the_close_one(self):
        with self.assertRaises(RC.RecipeError) as c:
            RC.resolve(self.sm(), 'open')
        self.assertEqual(c.exception.kind, 'not-found')
        self.assertIn('open-add', c.exception.message)
        self.assertEqual(c.exception.extra['next'], 'frostline recipe open-add')
        with self.assertRaises(RC.RecipeError) as c:
            RC.resolve(None, 'x')
        self.assertIn('no .frostline/recipes folder', c.exception.message)

    def test_no_name_runs_the_default_or_asks(self):
        with self.assertRaises(RC.RecipeError) as c:
            RC.resolve(self.sm(), None)
        self.assertEqual(c.exception.kind, 'usage')
        write(self.repo / '.frostline', 'project.yaml', 'default_recipe: say\n')
        self.assertEqual(RC.resolve(self.sm(), None)['name'], 'say')

    def test_the_arguments_after_recipe_split_into_a_name_and_flow_options(self):
        self.assertEqual(RC.split_args(['open-add', '-e', 'A=1', '--strict', '--app=X']), ('open-add', ['-e', 'A=1', '--strict', '--app=X']))
        self.assertEqual(RC.split_args(['--env-file', 'f', 'say']), ('say', ['--env-file', 'f']))
        self.assertEqual(RC.split_args([]), (None, []))
        for bad in (['a', 'b'], ['a', '--nope']):
            with self.assertRaises(RC.RecipeError):
                RC.split_args(bad)

    def test_the_project_app_is_the_default_app_and_never_overrides_one_given(self):
        write(self.repo / '.frostline', 'project.yaml', 'app: T3Code\n')
        row = RC.resolve(self.sm(), 'say')
        base, app = RC.flow_args(row, ['-e', 'A=1'], self.sm())
        self.assertEqual((base[:2], base[2:], app), (['flow', row['file']], ['-e', 'A=1'], 'T3Code'))
        self.assertIsNone(RC.flow_args(row, ['--app', 'Other'], self.sm())[1])
        self.assertIsNone(RC.flow_args(row, ['--app=Other'], self.sm())[1])
        self.assertIsNone(RC.flow_args(row, [], None)[1])


class Answers(unittest.TestCase):
    row = {'name': 'open-add', 'file': '/r/.frostline/recipes/open-add.yaml', 'where': 'project'}

    def test_a_pass_keeps_the_flow_report_and_names_the_recipe(self):
        out = RC.shape(PASSED, self.row, 'T3Code')
        self.assertEqual((out['ok'], out['passed'], out['recipe']), (True, 2, dict(self.row, app='T3Code')))
        self.assertIn('+ recipe open-add: 2 steps passed (2.8 s)', RC.run_lines(out)[0])

    def test_a_failure_says_which_step_what_it_expected_what_is_on_screen_and_what_to_edit(self):
        out = RC.shape(FAILED, self.row)
        rec = out['recipe']
        self.assertEqual((rec['step'], rec['command']), ('2', 'tapOn'))
        self.assertEqual(rec['expected'], {'command': 'tapOn', 'target': {'text': 'Server nickname'}})
        self.assertEqual(rec['actual']['visible'], ['Address', 'Code', 'Pairing code', 'Back'])   # once each
        self.assertEqual(rec['screenshot'], '/home/me/flow-failure-1.png')
        self.assertIn('step 2 (tapOn) of /r/.frostline/recipes/open-add.yaml', out['next'])
        self.assertIn('frostline recipe open-add', out['next'])
        self.assertEqual((out['ok'], out['error'], out['passed'], out['failed']), (False, 'flow-failed', 1, 1))   # the flow's own fields stay
        self.assertEqual(out['message'], "recipe open-add: step 2 (tapOn) no longer matches: no visible element matches")
        text = '\n'.join(RC.run_lines(out))
        for part in ('step 2 (tapOn)', "expected: tapOn {'text': 'Server nickname'}", 'on screen: Address, Code', 'screenshot: /home/me/flow-failure-1.png'):
            self.assertIn(part, text)

    def test_a_long_screen_is_cut_and_says_how_much(self):
        out = RC.shape(dict(FAILED, visible=['label %d' % i for i in range(RC.MAX_SHOWN + 9)]), self.row)
        self.assertEqual((len(out['recipe']['actual']['visible']), out['recipe']['actual']['more']), (RC.MAX_SHOWN, 9))

    def test_a_failure_without_a_step_still_names_the_recipe(self):
        out = RC.shape({'ok': False, 'error': 'usage', 'message': 'bad app'}, self.row)
        self.assertEqual((out['recipe']['name'], out['error'], 'step' in out['recipe']), ('open-add', 'usage', False))

    def test_a_session_started_another_way_is_not_a_reason_to_fail(self):
        refused = {'ok': False, 'error': 'unsupported', 'message': 'YAML cannot replace an active app build; stop it before selecting another --app'}
        self.assertTrue(RC.wants_retry_without_app(refused, 'T3Code'))
        self.assertFalse(RC.wants_retry_without_app(refused, None))
        self.assertFalse(RC.wants_retry_without_app(FAILED, 'T3Code'))


def tempfile_gettempdir():
    import tempfile
    return tempfile.gettempdir()


class Checks(unittest.TestCase):
    row = {'name': 'r', 'file': '/r/.frostline/recipes/r.yaml', 'where': 'project'}

    def test_a_recipe_of_taps_alone_passes_with_a_warning_and_one_that_ends_on_an_assert_does_not(self):
        taps = dict(PASSED, steps=[{'n': '1', 'cmd': 'tapOn'}, {'n': '2', 'cmd': 'inputText'}])
        out = RC.shape(taps, self.row)
        self.assertTrue(out['unchecked'])
        self.assertIn('passes on any screen', out['warning'])
        self.assertIn('! no step of this recipe checks the screen', '\n'.join(RC.run_lines(out)))
        for cmd in ('assertVisible', 'extendedWaitUntil', 'assertNotVisible'):
            ok = RC.shape(dict(PASSED, steps=[{'n': '1', 'cmd': 'tapOn'}, {'n': '2', 'cmd': cmd}]), self.row)
            self.assertNotIn('unchecked', ok, cmd)
        self.assertNotIn('unchecked', RC.shape(PASSED, self.row))   # a report without steps says nothing either way

    def test_the_list_marks_a_recipe_with_no_check(self):
        d = Path(scratch_dir(prefix='fl-rec-k-')).resolve()
        write(d / 'r', 'tap.yaml', '# taps only\nappId: x\n---\n- tapOn: a\n- inputText: b\n')
        write(d / 'r', 'ok.yaml', '# ends on a check\nappId: x\n---\n- tapOn: a\n- assertVisible: b\n')
        write(d / 'r', 'wait.yaml', '# waits\n- extendedWaitUntil: {visible: x}\n')
        rows, _ = P.recipes_in(d / 'r', 'project')
        self.assertEqual({r['name']: r['checks'] for r in rows}, {'ok': True, 'tap': False, 'wait': True})
        out = {'recipes': P.public({'recipes': rows})['recipes'], 'project': None, 'next': 'x'}
        self.assertIn('! no step checks the screen', '\n'.join(RC.listing_lines(out)))
        self.assertEqual([r.get('checks') for r in out['recipes']], [None, False, None])   # only the missing check is told


class Client(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(prefix='fl-rec-c-')).resolve()
        self.repo = self.d / 'repo'
        self.rec = self.repo / '.frostline' / 'recipes'
        write(self.rec, 'open-add.yaml', '# open the Add environment screen\n')
        write(self.repo / '.frostline', 'project.yaml', 'app: T3Code\n')
        self.home = self.d / 'home'
        self.home.mkdir()
        self.calls = []
        self.answers = []
        self.cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.cwd)
        env = mock.patch.dict(os.environ, {'HOME': str(self.home)})
        env.start()
        self.addCleanup(env.stop)

        def capture(args, json_out, interactive):
            self.calls.append(list(args))
            rc, report = self.answers.pop(0)
            return rc, json.dumps(report) + '\n'
        p = mock.patch.object(FCL, '_capture_flow', capture)
        p.start()
        self.addCleanup(p.stop)

    def run_recipe(self, argv, json_out=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = FCL.recipe_as_caller(['recipe'] + argv, json_out, False)
        return rc, out.getvalue(), err.getvalue()

    def test_a_recipe_runs_as_flow_on_the_project_app_and_the_answer_names_it(self):
        self.answers = [(0, PASSED)]
        rc, out, _ = self.run_recipe(['open-add', '-e', 'A=1'])
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls, [['flow', str(self.rec / 'open-add.yaml'), '-e', 'A=1', '--app', 'T3Code']])
        o = json.loads(out.splitlines()[-1])
        self.assertEqual((o['ok'], o['cmd'], o['recipe']['name'], o['recipe']['app']), (True, 'recipe', 'open-add', 'T3Code'))

    def test_dry_run_through_cli_and_mcp_for_named_default_and_list(self):
        write(self.repo / '.frostline', 'project.yaml', 'app: T3Code\ndefault_recipe: open-add\n')

        def invoke(argv):
            rc, stdout, _ = self.run_recipe([arg for arg in argv[1:] if arg != '--json'])
            return mock.Mock(returncode=rc, stdout=stdout.encode())

        for checked in (True, False):
            plan = {'ok': True, 'dry_run': True, 'steps': 2,
                    'commands': {'tapOn': 1, 'assertVisible' if checked else 'inputText': 1}}
            for target in (['open-add'], []):
                for route in ('cli', 'terminal', 'mcp cli'):
                    with self.subTest(checked=checked, target=target, route=route):
                        args = target + ['--dry-run']
                        self.answers = [(0, plan)]
                        if route == 'mcp cli':
                            report = MM.member_call('cli', {'argv': ['recipe'] + args}, None, invoke)
                        else:
                            rc, out, _ = self.run_recipe(args, json_out=route != 'terminal')
                            self.assertEqual(rc, 0)
                            if route == 'terminal':
                                self.assertIn('would run 2 steps', out)
                                self.assertEqual('no step of this recipe checks' in out, not checked)
                                continue
                            report = json.loads(out)
                        self.assertEqual((report['ok'], report['dry_run'], report['steps']), (True, True, 2))
                        self.assertEqual(report.get('unchecked', False), not checked)
            self.assertEqual(self.answers, [])
        args = ['recipe', 'list', '--dry-run']
        self.assertTrue(json.loads(self.run_recipe(args[1:])[1])['ok'])
        self.assertTrue(MM.member_call('cli', {'argv': args}, None, invoke)['ok'])

    def test_a_failed_recipe_keeps_the_flow_exit_status_and_explains_itself(self):
        self.answers = [(11, FAILED)]
        rc, out, _ = self.run_recipe(['open-add'])
        o = json.loads(out.splitlines()[-1])
        self.assertEqual((rc, o['ok'], o['error'], o['recipe']['step']), (11, False, 'flow-failed', '2'))
        self.answers = [(11, FAILED)]
        rc, text, _ = self.run_recipe(['open-add'], json_out=False)
        self.assertEqual(rc, 11)
        self.assertIn('x recipe open-add: step 2 (tapOn) no longer matches', text)
        self.assertIn('Next: step 2 (tapOn)', text)

    def test_the_project_app_is_dropped_when_the_session_up_was_started_another_way(self):
        refused = {'ok': False, 'error': 'unsupported', 'message': 'YAML cannot replace an active app build; stop it first'}
        self.answers = [(12, refused), (0, PASSED)]
        rc, out, _ = self.run_recipe(['open-add'])
        self.assertEqual(rc, 0)
        self.assertIn('--app', self.calls[0])
        self.assertNotIn('--app', self.calls[1])
        self.assertNotIn('app', json.loads(out.splitlines()[-1])['recipe'])

    def test_list_and_the_errors_never_start_a_flow(self):
        rc, out, _ = self.run_recipe(['list'])
        o = json.loads(out)
        self.assertEqual((rc, o['cmd'], [r['name'] for r in o['recipes']], o['project_file']), (0, 'recipe', ['open-add'], {'app': 'T3Code'}))
        rc, out, err = self.run_recipe(['open'])
        o = json.loads(out)
        self.assertEqual((rc, o['error'], o['next']), (2, 'not-found', 'frostline recipe open-add'))
        self.assertEqual(json.loads(self.run_recipe(['nope'])[1])['next'], 'frostline recipe list')
        self.assertIn('recipes: open-add', o['message'])
        rc, out, _ = self.run_recipe(['a', 'b'])
        self.assertEqual(json.loads(out)['error'], 'usage')
        self.assertEqual(self.calls, [])

    def test_text_list(self):
        rc, out, _ = self.run_recipe(['list'], json_out=False)
        self.assertIn('1 recipe in %s' % self.repo, out)
        self.assertIn('open-add  open the Add environment screen', out)


class Mcp(unittest.TestCase):
    def test_flow_takes_a_recipe_and_an_app_and_values(self):
        self.assertEqual(M.argv_for('flow', {'recipe': 'open-dev', 'app': 'T3Code', 'env': {'URL': 'http://x', 'A': 'b'}, 'env_file': '/home/me/s.env'}),
                         ['recipe', 'open-dev', '--app=T3Code', '--env-file=/home/me/s.env', '-e', 'A=b', '-e', 'URL=http://x'])
        self.assertEqual(M.argv_for('flow', {'recipe': 'list'}), ['recipe', 'list'])
        self.assertEqual(M.argv_for('flow', {'file': '/f.yaml', 'app': 'X', 'env': {'K': 'v'}}), ['flow', '/f.yaml', '-e', 'K=v', '--app=X'])

    def test_app_and_live_are_the_same_fields_as_tooling_903_adds(self):
        """#903 (tooling) adds `app` and `live` to the MCP flow tool: the same name, type, check and one-token form, so whichever
        lands second rebases without a change of meaning"""
        props = {n: s for n, _, s in M.TOOLS}['flow']['properties']
        self.assertEqual(props['app']['type'], 'string')
        self.assertEqual(props['live']['type'], 'boolean')
        self.assertIn('idle device', props['app']['description'])
        self.assertIn('an added app\'s name', props['app']['description'])
        for app in ('settings', 'My App', '-odd', '/home/me/My.app'):
            self.assertIn('--app=' + app, M.argv_for('flow', {'file': '/home/me/login.yaml', 'app': app}))
            self.assertIn('--app=' + app, M.argv_for('flow', {'recipe': 'x', 'app': app}))
        self.assertIn('--live', M.argv_for('flow', {'file': '/home/me/x.json', 'live': True}))
        self.assertFalse(any(x.startswith('--app') for x in M.argv_for('flow', {'file': '/home/me/x.yaml'})))
        for bad in ('', '   ', 5, ['x']):
            for call in ({'file': '/x.yaml'}, {'recipe': 'x'}):
                with self.assertRaises(ValueError, msg=str(bad)):
                    M.argv_for('flow', dict(call, app=bad))

    def test_the_arguments_are_checked(self):
        for bad in ({'recipe': 'a', 'yaml': 'x'}, {'recipe': 'a', 'file': '/f'}, {'recipe': 'a', 'env': {'bad name': 'v'}},
                    {'recipe': 'a', 'env': {'K': 3}}, {'recipe': '-x'}, {}):
            with self.assertRaises(ValueError, msg=str(bad)):
                M.argv_for('flow', bad)

    def test_the_schema_lists_the_new_arguments(self):
        props = {n: s for n, _, s in M.TOOLS}['flow']['properties']
        for k in ('recipe', 'app', 'env', 'env_file'):
            self.assertIn(k, props)

    def test_a_flow_with_an_env_file_is_answered_by_the_member_and_inline_text_becomes_a_file_of_yours(self):
        self.assertTrue(MM.member_tool('flow', {'file': '/f.yaml', 'env_file': '/home/me/s.env'}))
        self.assertFalse(MM.member_tool('flow', {'file': '/f.yaml', 'env': {'A': 'b'}}))
        seen = {}

        def invoke(argv):
            path = argv[argv.index('flow') + 1]
            seen['path'], seen['text'] = path, Path(path).read_text()
            seen['mode'] = os.stat(path).st_mode & 0o777
            seen['dir'] = os.path.dirname(path)
            seen['dirmode'] = os.stat(seen['dir']).st_mode & 0o777
            return mock.Mock(stdout=json.dumps({'ok': True, 'passed': 1}), returncode=0)
        out = MM.member_call('flow', {'yaml': 'appId: x\n---\n- launchApp\n', 'env_file': '/home/me/s.env'}, None, invoke)
        self.assertTrue(out['ok'])
        self.assertEqual((seen['text'], seen['mode'], seen['dirmode']), ('appId: x\n---\n- launchApp\n', 0o644, 0o700))   # its own private folder, the file readable so it is staged
        self.assertNotEqual(seen['dir'], tempfile_gettempdir())
        self.assertFalse(os.path.exists(seen['dir']))
        self.assertIn('NOT secret', {n: d for n, d, _ in M.TOOLS}['flow'] and {n: s for n, _, s in M.TOOLS}['flow']['properties']['env']['description'])

    def test_a_recipe_call_is_answered_by_the_member_process_not_the_service(self):
        self.assertTrue(MM.member_tool('flow', {'recipe': 'x'}))
        self.assertFalse(MM.member_tool('flow', {'yaml': 'x'}))
        self.assertFalse(MM.member_tool('flow', None))
        self.assertTrue(MM.member_tool('up', {}))
        seen = []

        def invoke(argv):
            seen.append(argv)
            return mock.Mock(stdout=json.dumps({'ok': True, 'passed': 2, 'cmd': 'recipe'}), returncode=0)
        out = MM.member_call('flow', {'recipe': 'open-add', 'app': 'T3Code'}, None, invoke)
        self.assertEqual(seen, [['recipe', 'open-add', '--app=T3Code', '--json']])
        self.assertEqual((out['ok'], out['passed']), (True, 2))


if __name__ == '__main__':
    unittest.main()
