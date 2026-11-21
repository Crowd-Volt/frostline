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
import frostline_mcp as M      # noqa: E402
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

    def test_the_forms_are_real_mcp_calls(self):
        tools = {n: s for n, _, s in M.TOOLS}
        for form in CU.LOOP_FORMS:
            self.assertIn(form['tool'], tools, form)
            for key in form.get('arguments', {}):
                self.assertIn(key, tools[form['tool']]['properties'] if key != 'then' else {'then': 1}, '%s has no argument %s' % (form['tool'], key))
        say = next(f for f in CU.LOOP_FORMS if f['tool'] == 'type')
        self.assertEqual(M.argv_for('type', {k: v for k, v in say['arguments'].items() if k != 'then'}),
                         ['type', '--into=Message', '--submit=return', '--', 'hello'])
        self.assertIn('type', M.THEN_LOOK_TOOLS)
        look = next(f for f in CU.LOOP_FORMS if f['tool'] == 'tap_label')
        self.assertEqual(look['arguments'].get('then'), 'look')
        self.assertIn('tap_label', M.THEN_LOOK_TOOLS)

    def test_the_example_recipe_is_a_flow_the_cli_accepts(self):
        d = scratch_dir(prefix='fl-loop-ex-')
        path = Path(d) / 'open-dev.yaml'
        path.write_text('\n'.join(CU.LOOP_RECIPE) + '\n')
        p = subprocess.run([sys.executable, '-B', str(TOOLS_DIR / 'frostline.py'), 'flow', str(path), '--dry-run', '--app-id', 'com.example.MyApp', '--json'],
                           capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, FROSTLINE_HOME=str(TOOLS_DIR.parent), FROSTLINE_STATE=d))
        self.assertEqual(p.returncode, 0, p.stdout[-400:] + p.stderr[-400:])
        self.assertTrue(json.loads(p.stdout.strip().splitlines()[-1])['ok'])
        self.assertEqual(P.description_of(path), 'open the dev bundle and hide the dev overlay')

    def test_the_cli_prints_it_as_text_and_as_json(self):
        env = dict(os.environ, FROSTLINE_HOME=str(TOOLS_DIR.parent))
        p = subprocess.run([sys.executable, '-B', str(TOOLS_DIR / 'frostline.py'), 'help', 'loop', '--json'],
                           capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-300:])
        o = json.loads(p.stdout)
        self.assertEqual((o['ok'], o['topic'], len(o['steps']), len(o['one_call_forms'])), (True, 'loop', len(CU.LOOP), len(CU.LOOP_FORMS)))
        text = subprocess.run([sys.executable, '-B', str(TOOLS_DIR / 'frostline.py'), 'help', 'loop'], capture_output=True, text=True,
                              env=dict(env, FROSTLINE_OUTPUT='human'), timeout=60)
        self.assertEqual(text.returncode, 0, text.stderr[-300:])
        for st in CU.LOOP:
            self.assertIn(st['cli'], text.stdout)
        for form in CU.LOOP_FORMS:
            for line in form['cli'].splitlines():
                self.assertIn(line, text.stdout)

    def test_the_mcp_help_tool_asks_the_cli_for_it(self):
        self.assertEqual(M.argv_for('help', {'verb': 'loop'}), ['help', '--json', 'loop'])
        self.assertRegex(M.INSTRUCTIONS, r'verb "loop"')
        self.assertEqual(DC.internal_words(M.INSTRUCTIONS), [])

    def test_the_agent_page_shows_the_same_commands(self):
        skill = (DC.AGENT_DOCS / 'SKILL.md').read_text()
        self.assertIn('## The loop', skill)
        block = skill[skill.index('## The loop'):skill.index('## 1. The first hour')]
        for cli in ('frostline dev', 'frostline recipe NAME', 'frostline type "hello" --into "Message" --submit', CU.LOOP[2]['cli'], CU.LOOP[3]['cli'],
                    CU.LOOP[6]['cli']):   # what the page keeps; `help loop` carries every form and step (checked above)
            self.assertIn(cli, block)
        self.assertIn('`help loop`', block)
        self.assertLessEqual(len(block.splitlines()), 20)
        self.assertLessEqual(len(block.encode()), 1600)   # the page is 8.8k tokens of a 19.8k prefix: the block earns 1.6 kB
        self.assertEqual(DC.internal_words(block), [])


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
            mock.patch.object(FCL, 'sudo_argv', lambda args, interactive, device=None: [sys.executable, '-B', str(self.fake)] + list(args)),
            mock.patch.dict(os.environ, {'HOME': str(self.home)}),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])

    def run_note(self, argv, json_out, **env):
        sm = P.summary(self.repo, home=self.home)
        buf = io.StringIO()
        with mock.patch.dict(os.environ, env), redirect_stdout(buf):
            code = FCL.run_with_project(argv, sm, json_out, False)
        return code, buf.getvalue()

    def test_json_adds_the_recipes_to_the_last_line_and_keeps_the_rest(self):
        code, out = self.run_note(['status'], True)
        lines = out.splitlines()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(lines[0]), {'ok': True, 'note': 'an earlier line'})
        last = json.loads(lines[-1])
        self.assertEqual((last['ok'], last['state'], last['project']), (True, 'ready', str(self.repo)))
        self.assertEqual([(r['name'], r['description']) for r in last['recipes']], [('open-dj', 'open the DJ chat')])

    def test_the_exit_status_and_a_failed_answer_are_the_services(self):
        code, out = self.run_note(['up', 'bad'], True, FAKE_EXIT='3')
        self.assertEqual(code, 3)
        self.assertFalse(json.loads(out.splitlines()[-1])['ok'])

    def test_text_gets_one_line_after_the_answer(self):
        code, out = self.run_note(['status'], False, FAKE_HUMAN='1')
        self.assertEqual(out.splitlines()[0], '+ session ready')
        self.assertTrue(out.splitlines()[-1].startswith('recipes here: open-dj'))

    def test_an_answer_that_is_not_json_is_printed_untouched(self):
        code, out = self.run_note(['status'], True, FAKE_HUMAN='1')
        self.assertEqual(out, '+ session ready\n')

    def test_the_mcp_up_result_keeps_the_recipes(self):
        record = {'ok': True, 'state': 'ready', 'cmd': 'up', 'session': 's', 'boot': {'x': 1}, 'ms': 5,
                  'project': str(self.repo), 'recipes': [{'name': 'open-dj', 'description': 'open the DJ chat'}]}
        for tool in ('up', 'status'):
            shaped = json.loads(M.shape_result(tool, {'device': None}, json.dumps(record), 0))
            self.assertEqual([r['name'] for r in shaped['recipes']], ['open-dj'], tool)
            self.assertEqual(shaped['project'], str(self.repo))

    def test_a_note_never_stops_a_command(self):
        with mock.patch.dict(sys.modules, {'frostline_project': None}):
            self.assertIsNone(FCL.project_note())
        with mock.patch.object(P, 'summary', side_effect=OSError('unreadable')):
            self.assertIsNone(FCL.project_note())


if __name__ == '__main__':
    unittest.main()
