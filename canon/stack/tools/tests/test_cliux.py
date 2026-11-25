"""tooling lane (TOOLING-GAP-AUDIT row 14): --help after any verb, any --minutes, aliases and did-you-mean for the verbs and
flags agents guessed, `frostline help --json`, `update --json`.
Run: python3 -m unittest canon/stack/tools/tests/test_cliux.py"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-cliux-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_cliux as CU  # noqa: E402
import frostline_core as F  # noqa: E402

CLI = [sys.executable, '-B', str(HERE / 'frostline.py')]


def run(*args):
    env = dict(os.environ, FROSTLINE_OUTPUT='json')
    p = subprocess.run(CLI + list(args), capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env, timeout=60)
    return p.returncode, p.stdout, p.stderr


def last_json(out):
    return json.loads(out.strip().splitlines()[-1])


class RetiredWorkflows(unittest.TestCase):
    def test_down_purge_is_removed_at_the_service_entry_point(self) -> None:
        reply = last_json(run('down', '--purge', '--json')[1])
        self.assertEqual(reply['error'], 'removed')
        self.assertEqual(reply['message'], 'Build on your machine or build service, then upload the app with `frostline add PATH`.')


class Minutes(unittest.TestCase):
    def test_any_whole_number(self):
        p = F.parser()
        for v in (1, 5, 30, 45, 90, 1440):
            self.assertEqual(p.parse_args(['up', 'X', '--minutes', str(v)]).minutes, v)
        self.assertEqual(p.parse_args(['up', 'X']).minutes, 23)
        self.assertEqual(p.parse_args(['test', 'X', '--minutes', '30']).minutes, 30)

    def test_refusal_says_unit_and_range(self):
        for bad in ('0', '1441', '7.5', 'ten'):
            code, out, _ = run('up', 'X', '--minutes', bad)
            self.assertEqual(code, 2, bad)
            o = last_json(out)
            self.assertEqual(o['error'], 'usage')
            self.assertIn('wall-clock minutes from 1 to 1440', o['message'])
            self.assertIn('time-scale', o['message'])
            self.assertEqual(o['cmd'], 'up')

    def test_launcher_takes_the_same_range(self):
        # MEASURED on lab-clean1 (4.37.3): up --minutes 5 failed in launch.py with "--app-seconds: invalid choice: 300"
        src = (HERE.parent / 'runner' / 'launch.py').read_text()
        self.assertIn("'--app-seconds', type=int, choices=range(60, 86401)", src)
        self.assertNotIn('choices=(600, 1380, 3600, 86400)', src)
        self.assertEqual((1 * 60, CU.MINUTES_MAX * 60), (60, 86400))



class Guessed(unittest.TestCase):
    def test_aliases_run_the_verb(self):
        self.assertEqual(CU.canonical(['list', '--x']), ['apps', '--x'])
        self.assertEqual(CU.canonical(['ui']), ['ui-tree'])
        self.assertEqual(CU.canonical(['tap', 'list']), ['tap', 'list'])
        code, out, _ = run('list')
        self.assertEqual((code, last_json(out)['cmd']), (0, 'apps'))

    def test_unknown_verbs_say_what_to_run(self):
        for word, want in (('tap-text', 'frostline tap --text'), ('location', 'up NAME --location'), ('screnshot', 'screenshot'),
                           ('statsu', 'status'), ('launch', 'frostline up')):
            code, out, _ = run(word)
            o = last_json(out)
            self.assertEqual((code, o['error']), (2, 'usage'), word)
            self.assertIn(want, o['message'] + ' ' + o['next'], word)
            self.assertNotIn('choose from', o['message'])
            self.assertLess(len(o['usage']), 120)

    def test_unknown_flags_say_what_to_pass(self):
        cases = ((['tap', '10', '10', '--ms', '400'], '--hold MS'), (['screenshot', '--out', '/tmp/x.png'], 'frostline screenshot PATH'),
                 (['status', '--session', 'a'], '--device NAME'), (['type', 'x', '--focus', 'Search'], 'tap-label LABEL'),
                 (['status', '--clear-state'], 'up, relaunch'), (['up', 'X', '--timeuot', '5'], '--timeout'),
                 (['down', '--native'], '--native is an option of: logs'))   # look, record and screenshot have it too: the list grows with the stack
        for argv, want in cases:
            code, out, _ = run(*argv)
            o = last_json(out)
            self.assertEqual((code, o['error']), (2, 'usage'), argv)
            self.assertIn(want, o['next'], argv)
            self.assertEqual(o['cmd'], argv[0])
            self.assertIn('usage: frostline %s' % argv[0], o['usage'])

    def test_look_positional_path_points_to_screenshot(self) -> None:
        for tail in (['PATH'], ['--image', 'my screen.png'], ['--', '-screen.png']):
            with self.subTest(tail=tail):
                code, out, _ = run('look', *tail)
                reply = last_json(out)
                self.assertEqual((code, reply['error'], reply['cmd']), (2, 'usage', 'look'))
                self.assertEqual(reply['next'], 'frostline screenshot PATH')
                self.assertEqual(reply['message'], 'look no longer saves a file; use `frostline screenshot PATH` '
                                                   '(or `look --image` for inline JSON)')

        code, out, _ = run('look', '--unknown')
        self.assertEqual(code, 2)
        self.assertIn('unrecognized arguments: --unknown', last_json(out)['message'])

    def test_exact_is_accepted(self):
        p = F.parser()
        for verb in ('tap-label', 'find', 'wait-for'):
            self.assertTrue(p.parse_args([verb, 'Done', '--exact']).exact)

    def test_no_verb(self):
        code, out, _ = run('-v', '--timeout', '3')
        self.assertEqual(code, 2)


class Help(unittest.TestCase):
    def test_help_wins_over_positionals(self):
        self.assertTrue(CU.help_requested(['--name', 'x', '--help']))
        self.assertTrue(CU.help_requested(['-h']))
        self.assertFalse(CU.help_requested(['--', '--help']))
        self.assertFalse(CU.help_requested(['MyApp.app']))
        for verb in ('add', 'up', 'screenshot', 'record', 'push-file'):
            code, out, _ = run(verb, '--help')
            self.assertEqual(code, 0, verb)
            self.assertIn('usage: frostline %s' % verb, out)

    def test_client_hands_help_over_before_staging(self):
        src = (HERE / 'frostline_client_main.py').read_text()
        self.assertLess(src.index('CU.help_requested(argv[1:])'), src.index("if argv and argv[0] == 'flow'"))
        with tempfile.TemporaryDirectory() as d:   # a fake sudo that prints its argv: the client must reach it, not "no file"
            fake = Path(d) / 'frostline'
            fake.write_text('#!/bin/sh\necho "$@"\n')
            fake.chmod(0o755)
            code = ('import sys, runpy; sys.argv = ["frostline", "add", "--help"]; import os\n'
                    'sys.path.insert(0, %r); import frostline_client as C; C.SUDO = %r; C.main()' % (str(HERE), str(fake)))
            p = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                               env=dict(os.environ, FROSTLINE_HOME=str(HERE.parent.parent)), timeout=30)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue(p.stdout.strip().endswith(' add --help'), p.stdout)
            self.assertNotIn('no file or folder', p.stdout + p.stderr)

    def test_help_verb(self):
        code, out, _ = run('help', 'up')
        self.assertEqual(code, 0)
        self.assertIn('usage: frostline up', out)
        code, out, _ = run('help', 'nosuch')
        self.assertEqual((code, last_json(out)['error']), (2, 'usage'))

    def test_help_json(self):
        code, out, _ = run('help', '--json')
        self.assertEqual(code, 0)
        o = json.loads(out)
        names = {v['name'] for v in o['verbs']}
        for must in ('up', 'down', 'tap', 'screenshot', 'logs', 'doctor', 'setup', 'update', 'mcp'):
            self.assertIn(must, names)
        self.assertFalse([n for n in names if n.startswith('_')])
        self.assertNotIn('exec', names)
        self.assertNotIn('prewarm', names)
        up = next(v for v in o['verbs'] if v['name'] == 'up')
        mins = next(a for a in up['args'] if a['name'] == 'minutes')
        self.assertEqual((mins['min'], mins['max'], mins['default'], mins['unit']), (1, 1440, 23, 'min (wall)'))
        self.assertTrue(up['examples'])
        tap = next(v for v in o['verbs'] if v['name'] == 'tap')
        self.assertEqual(next(a for a in tap['args'] if a['name'] == 'hold')['unit'], 'ms (app time)')
        self.assertEqual(o['exit_codes']['usage'], 2)
        self.assertEqual(o['aliases']['list'], 'apps')
        self.assertIn('app', o['units']['ms'].lower())
        for v in o['verbs']:   # no provenance, no suppressed option
            for a in v['args']:
                self.assertNotEqual(a.get('help'), '==SUPPRESS==')
        code, out, _ = run('help', 'tap', '--json')
        self.assertEqual([v['name'] for v in json.loads(out)['verbs']], ['tap'])

    def test_help_all_lists_every_verb(self):   # DOGFOOD-1 #7
        code, out, _ = run('help', '--all')
        self.assertEqual(code, 0)
        for verb in ('push-file', 'record', 'relaunch', 'devices', 'find', 'down', 'status', 'mcp', 'setup'):
            self.assertRegex(out, r'(?m)^  %s\s+\S' % verb)
        self.assertNotIn('prewarm', out)
        code, out, _ = run('help', '--json')
        self.assertEqual([v['name'] for v in json.loads(out)['verbs'] if not v.get('summary')], [])

    def test_mcp_help_does_not_start_the_server(self):   # DOGFOOD-1 #7
        for flag in ('--help', '-h'):
            code, out, err = run('mcp', flag)
            self.assertEqual(code, 0)
            self.assertIn('frostline mcp --connect', out)
            self.assertIn('--device NAME', out)
            self.assertNotIn('ready', err)


    def test_update_takes_json(self):
        src = (HERE / 'frostline_update.py').read_text()
        self.assertIn("ap.add_argument('--json'", src)


if __name__ == '__main__':
    unittest.main()
