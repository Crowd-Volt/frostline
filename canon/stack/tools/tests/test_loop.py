"""agent-loop lane, item 1 (make what exists findable): the loop block exists once (frostline_cliux.LOOP*) and what a shell prints
(`frostline help loop`), what MCP returns (help with verb "loop"), what the agent page shows and what the CLI accepts agree; the
recipes a project keeps (`.frostline/recipes/NAME.yaml`) are found as the caller, safely and in bounded space, and `up` and `status`
name them through the installed client without changing the command's own answer or exit status.
Run: python3 -m unittest canon/stack/tools/tests/test_loop.py"""
from _scratch import scratch_dir
import importlib.util
import io
import json
import os
import subprocess
import sys
import textwrap
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-loop-'))
sys.dont_write_bytecode = True
_spec = importlib.util.spec_from_file_location('alpha_doc_check_loop', TOOLS_DIR.parent / 'kit' / 'alpha_doc_check.py')
DC = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(DC)
_argv = sys.argv
sys.argv = ['frostline']
import frostline_cliux as CU   # noqa: E402
import frostline_project as P  # noqa: E402
sys.argv = _argv
_cspec = importlib.util.spec_from_file_location('frostline_client_loop', TOOLS_DIR / 'frostline_client_main.py')
FCL = importlib.util.module_from_spec(_cspec)
_cspec.loader.exec_module(FCL)


def recipe(folder, name, text):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)
    return folder / name


# The execute tool's arguments, as the Go front serves them (recorded list; ruling 34).
EXECUTE_ARGS = set(next(t for t in json.loads((Path(__file__).resolve().parents[3] / 'go/codemode/testdata/mcp-tools.json').read_text())
                       if t['name'] == 'execute')['inputSchema']['properties'])


class LoopText(unittest.TestCase):
    def test_every_command_in_the_block_parses_and_nothing_internal_is_named(self):
        cli = DC.CLI()
        self.assertIn('help loop', CU.first_hour()['then'])
        self.assertIn('frostline help loop', '\n'.join(CU.first_hour_lines()))
        text = '\n'.join(['```sh'] + [st['cli'] for st in CU.LOOP] + [f['cli'] for f in CU.LOOP_FORMS] + ['```'])
        found = DC.commands(text)
        self.assertGreaterEqual(len(found), len(CU.LOOP) + len(CU.LOOP_FORMS))
        for n, cmd, _ in found:
            self.assertIsNone(cli.check(DC.tokens(cmd)), cmd)
        everything = json.dumps(CU.loop('x'))
        self.assertEqual(DC.internal_words(everything), [])

    def test_the_forms_use_code_mode(self):
        for form in CU.LOOP_FORMS:
            self.assertEqual(form['tool'], 'execute')
            self.assertIn('script', form['arguments'])
            self.assertLessEqual(set(form['arguments']), EXECUTE_ARGS)

    def test_the_example_flow_is_a_flow_the_cli_accepts(self):
        d = scratch_dir(prefix='fl-loop-ex-')
        path = Path(d) / 'open-dev.yaml'
        path.write_text('\n'.join(CU.LOOP_FLOW) + '\n')
        code = (f'import sys, json; sys.path.insert(0, {str(TOOLS_DIR)!r}); sys.argv = ["frostline"]; import frostline_core as C; '
                f'header, steps = C.flow_load({str(path)!r}, "com.example.MyApp"); print(json.dumps({{"ok": True, "steps": len(steps)}}))')
        p = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, FROSTLINE_HOME=str(TOOLS_DIR.parent), FROSTLINE_STATE=d, FL_FAKE_SESSIONS=str(Path(d) / 'fake-sessions.json'),
                                    PYTHONPATH=str(Path(__file__).resolve().parent / 'fake_core')))
        self.assertEqual(p.returncode, 0, p.stdout[-400:] + p.stderr[-400:])
        self.assertTrue(json.loads(p.stdout.strip().splitlines()[-1])['ok'])
        self.assertEqual(P.description_of(path), 'open the dev bundle and hide the dev overlay')

    def test_the_cli_prints_it_as_text_and_as_json(self):
        env = dict(os.environ, FROSTLINE_HOME=str(TOOLS_DIR.parent))
        p = subprocess.run([sys.executable, '-B', str(TOOLS_DIR / 'frostline.py'), 'help', 'loop', '--json'],
                           capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-300:])
        o = json.loads(p.stdout)
        self.assertEqual(o['flow_example'], CU.LOOP_FLOW)
        self.assertEqual((o['ok'], o['topic'], len(o['steps']), len(o['one_call_forms'])), (True, 'loop', len(CU.LOOP), len(CU.LOOP_FORMS)))
        text = subprocess.run([sys.executable, '-B', str(TOOLS_DIR / 'frostline.py'), 'help', 'loop'], capture_output=True, text=True,
                              env=dict(env, FROSTLINE_OUTPUT='human'), timeout=60)
        self.assertEqual(text.returncode, 0, text.stderr[-300:])
        self.assertIn('frostline test flow open-dev.yaml -e DEV_URL=', text.stdout)
        for st in CU.LOOP:
            self.assertIn(st['cli'], text.stdout)
        for form in CU.LOOP_FORMS:
            for line in form['cli'].splitlines():
                self.assertIn(line, text.stdout)


    def test_piped_help_is_text_and_an_asked_for_json_is_json(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != 'FROSTLINE_OUTPUT'}
        env['FROSTLINE_HOME'] = str(TOOLS_DIR.parent)
        cmd = [sys.executable, '-B', str(TOOLS_DIR / 'frostline.py'), 'help', 'loop']
        p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-300:])
        self.assertFalse(p.stdout.lstrip().startswith('{'), p.stdout[:200])
        self.assertIn('frostline test flow open-dev.yaml -e DEV_URL=', p.stdout)
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                           env=dict(env, FROSTLINE_OUTPUT='json'))
        self.assertEqual(json.loads(p.stdout)['topic'], 'loop')

    def test_the_agent_skill_shows_the_check_loop_and_links_to_examples(self):
        skill = (DC.AGENT_DOCS / 'SKILL.md').read_text()
        loop = skill.split('## The loop\n', 1)[1].split('## Flows\n', 1)[0]
        for example in ('frostline app add PATH', 'frostline up APP', 'frostline test flow PATH',
                        'd.tap("Open", {expect: {visible: "Details"}})', 'frostline look'):
            self.assertIn(example, loop)
        self.assertIn('frostline help loop', skill)


class Recipes(unittest.TestCase):
    def setUp(self):
        self.root = Path(scratch_dir(prefix='fl-loop-p-')).resolve()
        self.home = self.root / 'home'
        (self.home).mkdir()
        self.repo = self.root / 'repo'
        self.rec = self.repo / '.frostline' / 'recipes'
        (self.repo / 'src' / 'deep').mkdir(parents=True)

    def test_a_project_is_found_from_a_folder_inside_it(self):
        recipe(self.rec, 'open-dj.yaml', '# open the DJ chat\nappId: x\n---\n- tapOn: a\n')
        recipe(self.rec, 'hide-dev.yml', '\n\n# hide the dev menu\nappId: x\n---\n- tapOn: b\n')
        sm = P.summary(self.repo / 'src' / 'deep', home=self.home)
        self.assertEqual(sm['project'], str(self.repo))
        self.assertEqual([(r['name'], r['description'], r['where']) for r in sm['recipes']],
                         [('hide-dev', 'hide the dev menu', 'project'), ('open-dj', 'open the DJ chat', 'project')])
        self.assertEqual(P.line(sm).split('   ')[0], 'recipes here: hide-dev, open-dj')
        self.assertIn('frostline recipe hide-dev', P.line(sm))

    def test_nothing_to_tell_outside_a_project(self):
        self.assertIsNone(P.summary(self.root / 'home', home=self.home))
        self.assertEqual(P.line(None), '')
        self.assertIsNone(P.public(None))
        (self.repo / '.frostline').mkdir()   # a project with no recipes still says it is one
        sm = P.summary(self.repo, home=self.home)
        self.assertEqual((sm['project'], sm['recipes']), (str(self.repo), []))
        self.assertEqual(P.line(sm), '')

    def test_the_accounts_scratch_folder_is_listed_and_the_project_wins_a_name(self):
        recipe(self.rec, 'a.yaml', '# project a\n')
        recipe(self.home / '.frostline' / 'recipes', 'a.yaml', '# scratch a\n')
        recipe(self.home / '.frostline' / 'recipes', 'b.yaml', '# scratch b\n')
        sm = P.summary(self.repo, home=self.home)
        self.assertEqual([(r['name'], r['description'], r['where']) for r in sm['recipes']],
                         [('a', 'project a', 'project'), ('b', 'scratch b', 'box')])
        self.assertEqual(P.summary(self.home, home=self.home)['project'], str(self.home))   # run from home: one folder, once
        self.assertEqual(len(P.summary(self.home, home=self.home)['recipes']), 2)

    def test_links_big_files_odd_names_and_other_accounts_are_left_out(self):
        recipe(self.rec, 'ok.yaml', '# fine\n')
        recipe(self.rec, 'big.yaml', '# big\n' + '#' * P.MAX_RECIPE_BYTES)
        recipe(self.rec, 'bad name.yaml', '# no\n')
        recipe(self.rec, '.hidden.yaml', '# no\n')
        recipe(self.rec, 'notes.txt', '# no\n')
        (self.rec / 'dir.yaml').mkdir()
        outside = self.root / 'outside.yaml'
        outside.write_text('# outside\n')
        (self.rec / 'link.yaml').symlink_to(outside)
        sm = P.summary(self.repo, home=self.home)
        self.assertEqual([r['name'] for r in sm['recipes']], ['ok'])
        foreign = P.recipes_in(self.rec, 'project', uid=os.getuid() + 12345)[0]
        self.assertEqual(foreign, [])   # every file here is ours, not that account's, and not root's
        self.assertIsNone(P.find_root(self.repo, uid=os.getuid() + 12345))

    def test_a_folder_that_cannot_be_searched_is_no_project(self) -> None:
        # canary 11-30: the service user's working folder is a member's home; os.getcwd raises EACCES there
        with mock.patch.object(P.os, 'getcwd', side_effect=PermissionError(13, 'denied')):
            self.assertIsNone(P.find_root())
            self.assertIsNone(P.summary(home=self.home))

    def test_a_linked_recipe_folder_is_not_followed(self):
        real = self.root / 'elsewhere'
        recipe(real, 'x.yaml', '# x\n')
        (self.repo / '.frostline').mkdir()
        (self.repo / '.frostline' / 'recipes').symlink_to(real)
        sm = P.summary(self.repo, home=self.home)
        self.assertEqual(sm['recipes'], [])

    def test_descriptions_are_one_short_printable_line(self):
        recipe(self.rec, 'x.yaml', '# ' + 'long ' * 80 + '\n')
        recipe(self.rec, 'y.yaml', '# tab\there\x1b[31m red \x07 bell\n')
        recipe(self.rec, 'z.yaml', 'appId: x\n---\n- tapOn: a\n')
        got = {r['name']: r['description'] for r in P.summary(self.repo, home=self.home)['recipes']}
        self.assertLessEqual(len(got['x']), P.MAX_DESCRIPTION)
        self.assertTrue(got['x'].endswith('…'))
        self.assertTrue(got['y'].isprintable() and '\x1b' not in got['y'] and '\n' not in got['y'])
        self.assertEqual(got['z'], '')

    def test_a_folder_of_thousands_is_cut_and_says_so(self):
        for i in range(P.MAX_RECIPES + 7):
            recipe(self.rec, 'r%03d.yaml' % i, '# n %d\n' % i)
        sm = P.summary(self.repo, home=self.home)
        self.assertEqual((len(sm['recipes']), sm['cut']), (P.MAX_RECIPES, True))
        self.assertEqual(P.public(sm)['recipes_cut'], P.MAX_RECIPES)
        self.assertIn('and %d more' % (P.MAX_RECIPES - 8), P.line(sm))
        self.assertLess(len(json.dumps(P.public(sm))), 20000)

    def test_a_fifo_named_like_a_recipe_does_not_hang_the_note(self):
        fifo = self.rec / 'pipe.yaml'
        self.rec.mkdir(parents=True)
        os.mkfifo(fifo)
        recipe(self.rec, 'ok.yaml', '# fine\n')
        sm = P.summary(self.repo, home=self.home)
        self.assertEqual([r['name'] for r in sm['recipes']], ['ok'])


class ClientNote(unittest.TestCase):
    """`up` and `status` through the installed client: the service's answer is kept, the recipes are added to it"""

    FAKE = textwrap.dedent('''
        import json, os, sys
        a = sys.argv[1:]
        sys.stderr.write('progress on stderr\\n')
        if os.environ.get('FAKE_HUMAN'):
            print('+ session ready')
        else:
            print('{"ok": true, "note": "an earlier line"}')
            print(json.dumps({'ok': a[0] != 'up' or 'bad' not in a, 'cmd': a[0], 'state': 'ready'}))
        sys.exit(int(os.environ.get('FAKE_EXIT', '0')))
    ''')

    def setUp(self):
        self.d = Path(scratch_dir(prefix='fl-loop-c-')).resolve()
        self.fake = self.d / 'fake.py'
        self.fake.write_text(self.FAKE)
        self.repo = self.d / 'repo'
        self.rec = self.repo / '.frostline' / 'recipes'
        recipe(self.rec, 'open-dj.yaml', '# open the DJ chat\n')
        self.home = self.d / 'home'
        self.home.mkdir()
        self.patches = [
            mock.patch.object(FCL, 'dispatch_argv', lambda args, interactive, device=None: [sys.executable, '-B', str(self.fake)] + list(args)),
            mock.patch.dict(os.environ, {'HOME': str(self.home)}),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])

    def run_note(self, argv, json_out, **env):
        buf = io.StringIO()
        with mock.patch.dict(os.environ, env), redirect_stdout(buf):
            code = FCL.status_as_caller(argv, json_out, False)
        return code, buf.getvalue()

    def test_json_adds_default_device_to_the_last_line_and_keeps_the_rest(self):
        code, out = self.run_note(['status'], True)
        lines = out.splitlines()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(lines[0]), {'ok': True, 'note': 'an earlier line'})
        last = json.loads(lines[-1])
        self.assertEqual((last['ok'], last['state'], last['default_device']), (True, 'ready', None))
        self.assertNotIn('project', last)
        self.assertNotIn('recipes', last)

    def test_the_exit_status_and_a_failed_answer_are_the_services(self):
        code, out = self.run_note(['up', 'bad'], True, FAKE_EXIT='3')
        self.assertEqual(code, 3)
        self.assertFalse(json.loads(out.splitlines()[-1])['ok'])

    def test_text_gets_one_line_after_the_answer(self):
        code, out = self.run_note(['status'], False, FAKE_HUMAN='1')
        self.assertEqual(out.splitlines()[0], '+ session ready')
        self.assertEqual(out.splitlines()[-1].strip(), 'Default device  none')

    def test_an_answer_that_is_not_json_is_printed_untouched(self):
        code, out = self.run_note(['status'], True, FAKE_HUMAN='1')
        self.assertEqual(out, '+ session ready\n')


if __name__ == '__main__':
    unittest.main()
