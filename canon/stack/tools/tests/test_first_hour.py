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
sys.argv = _argv


# The execute tool's arguments, as the Go front serves them (recorded list; ruling 34).
EXECUTE_ARGS = set(next(t for t in json.loads((Path(__file__).resolve().parents[3] / 'go/codemode/testdata/mcp-tools.json').read_text())
                       if t['name'] == 'execute')['inputSchema']['properties'])


class FirstHour(unittest.TestCase):
    def test_every_step_is_a_real_tool_call_and_a_command_that_parses(self):
        cli = DC.CLI()
        self.assertGreaterEqual(len(CU.FIRST_HOUR), 10)
        for st in CU.FIRST_HOUR:
            self.assertIsNone(cli.check(DC.tokens(st['cli'])), st['cli'])
            self.assertEqual(DC.internal_words(st['goal'] + ' ' + st['ok_when']), [])
            if 'tool' in st:
                self.assertEqual(st['tool'], 'execute')
                self.assertIn('script', st['arguments'])
                self.assertLessEqual(set(st['arguments']), EXECUTE_ARGS)
        self.assertEqual(DC.internal_words(' '.join(CU.FIRST_HOUR_RULES)), [])


    def test_the_cli_prints_it_as_text_and_as_json(self):
        env = dict(os.environ, FROSTLINE_HOME=str(TOOLS_DIR.parent))
        p = subprocess.run([sys.executable, '-B', str(TOOLS_DIR / 'frostline.py'), 'help', 'first-hour', '--json'],
                           capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-300:])
        o = json.loads(p.stdout)
        self.assertEqual((o['ok'], o['topic'], len(o['steps']), len(o['rules'])), (True, 'first-hour', len(CU.FIRST_HOUR), 3))
        self.assertEqual([s['step'] for s in o['steps']], list(range(1, len(CU.FIRST_HOUR) + 1)))
        self.assertEqual(o['steps'][2]['tool'], 'execute')
        text = '\n'.join(CU.first_hour_lines())
        for st in CU.FIRST_HOUR:
            self.assertIn(st['cli'], text)

    def test_piped_help_is_text_and_an_asked_for_json_is_json(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != 'FROSTLINE_OUTPUT'}
        env['FROSTLINE_HOME'] = str(TOOLS_DIR.parent)
        cmd = [sys.executable, '-B', str(TOOLS_DIR / 'frostline.py'), 'help', 'first-hour']
        p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-300:])
        self.assertFalse(p.stdout.lstrip().startswith('{'), p.stdout[:200])
        self.assertIn(CU.FIRST_HOUR[0]['cli'], p.stdout)
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                           env=dict(env, FROSTLINE_OUTPUT='json'))
        self.assertEqual(json.loads(p.stdout)['topic'], 'first-hour')

    def test_the_agent_skill_points_to_the_first_hour_walkthrough(self):
        skill = (DC.AGENT_DOCS / 'SKILL.md').read_text()
        self.assertIn('frostline help first-hour', skill)
        self.assertIn('code-mode examples', skill)


if __name__ == '__main__':
    unittest.main()
