"""tooling lane (TOOLING-GAP-AUDIT row 14): the first-hour path exists once (frostline_cliux.FIRST_HOUR) and what an agent is
handed over MCP (tool first_hour), what a shell prints (frostline help first-hour) and what the agent docs show agree.
Run: python3 -m unittest canon/stack/tools/tests/test_first_hour.py"""
from _scratch import scratch_dir
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-fh-'))
sys.dont_write_bytecode = True
_spec = importlib.util.spec_from_file_location('alpha_doc_check_fh', TOOLS_DIR.parent / 'kit' / 'alpha_doc_check.py')
DC = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(DC)
_argv = sys.argv
sys.argv = ['frostline']
import frostline_cliux as CU   # noqa: E402
import frostline_mcp as M      # noqa: E402
import frostline_report as FR  # noqa: E402
sys.argv = _argv


class FirstHour(unittest.TestCase):
    def test_every_step_is_a_real_tool_call_and_a_command_that_parses(self):
        tools = {n: s for n, _, s in M.TOOLS}
        cli = DC.CLI()
        self.assertGreaterEqual(len(CU.FIRST_HOUR), 10)
        for st in CU.FIRST_HOUR:
            self.assertIn(st['tool'], tools, st)
            schema = tools[st['tool']]
            for k in schema.get('required', ()):
                self.assertIn(k, st['arguments'], st['tool'])
            for k in st['arguments']:
                self.assertIn(k, schema['properties'], '%s has no argument %s' % (st['tool'], k))
            self.assertIsNone(cli.check(DC.tokens(st['cli'])), st['cli'])
            self.assertEqual(DC.internal_words(st['goal'] + ' ' + st['ok_when']), [])
            try:   # the tool call makes the same verb as the command beside it
                argv = M.argv_for(st['tool'], dict(st['arguments']))
            except ValueError:
                continue   # a tool the server answers with more than one command (record)
            self.assertIsNone(cli.check([str(x) for x in argv]), st['tool'])
            self.assertEqual(str(argv[0]), DC.tokens(st['cli'])[0], st['tool'])
        self.assertEqual(DC.internal_words(' '.join(CU.FIRST_HOUR_RULES)), [])

    def test_the_mcp_tool_asks_the_cli_for_it(self):
        self.assertEqual(M.argv_for('first_hour', {}), ['help', 'first-hour', '--json'])
        self.assertRegex(M.INSTRUCTIONS, r'\bfirst_hour\b')
        desc = {n: d for n, d, _ in M.TOOLS}['first_hour']
        self.assertTrue(desc.startswith('Call this first.'))

    def test_the_cli_prints_it_as_text_and_as_json(self):
        env = dict(os.environ, FROSTLINE_HOME=str(TOOLS_DIR.parent))
        p = subprocess.run([sys.executable, '-B', str(TOOLS_DIR / 'frostline.py'), 'help', 'first-hour', '--json'],
                           capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-300:])
        o = json.loads(p.stdout)
        self.assertEqual((o['ok'], o['topic'], len(o['steps']), len(o['rules'])), (True, 'first-hour', len(CU.FIRST_HOUR), 3))
        self.assertEqual([s['step'] for s in o['steps']], list(range(1, len(CU.FIRST_HOUR) + 1)))
        self.assertEqual(o['steps'][2]['tool'], 'up')
        text = '\n'.join(CU.first_hour_lines())
        for st in CU.FIRST_HOUR:
            self.assertIn(st['cli'], text)

    def test_the_agent_docs_show_the_same_commands(self):
        skill = (DC.AGENT_DOCS / 'SKILL.md').read_text()
        first = skill[skill.index('## 1. The first hour'):skill.index('## 2.')]
        for st in CU.FIRST_HOUR:
            self.assertIn('frostline ' + DC.tokens(st['cli'])[0] + ' ', first, 'SKILL.md section 1 lacks: %s' % st['cli'])
        self.assertIn('frostline help first-hour', skill)
        self.assertIn('first_hour', skill)


class ReportHidesTypedText(unittest.TestCase):   # canon's audit of #695, F4
    def test_app_arg_values_and_typed_text_do_not_leave_in_a_bundle(self):
        rows = [{'t': 1, 'argv': ['up', 'Hello', '--app-arg', 'pin-4711', '--app-arg=other-9', '--minutes', '10'], 'result': {'ok': True}},
                {'t': 2, 'argv': ['type', 'my password text'], 'result': {'ok': True}},
                {'t': 3, 'argv': ['type', '--via', 'hid', 'second text'], 'result': {'ok': True}},
                {'t': 4, 'argv': ['tap-label', 'Sign in'], 'result': {'ok': True}}]
        text = FR.calls_for_report('\n'.join(json.dumps(r) for r in rows) + '\nnot json\n')
        for gone in ('pin-4711', 'other-9', 'my password text', 'second text'):
            self.assertNotIn(gone, text)
        got = [json.loads(l) for l in text.splitlines()[:4]]
        self.assertEqual(got[0]['argv'], ['up', 'Hello', '--app-arg', '<hidden>', '--app-arg=<hidden>', '--minutes', '10'])
        self.assertEqual(got[1]['argv'], ['type', '<16 chars>'])
        self.assertEqual(got[2]['argv'], ['type', '--via', 'hid', '<11 chars>'])
        self.assertEqual(got[3]['argv'], ['tap-label', 'Sign in'])
        self.assertEqual(text.splitlines()[4], 'not json')

    def test_the_bundle_copy_goes_through_it(self):
        src = (TOOLS_DIR / 'frostline_report.py').read_text()
        self.assertIn("(runw / name).write_text(calls_for_report(", src)


if __name__ == '__main__':
    unittest.main()
