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
import frostline_errors as ERR  # noqa: E402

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
        self.assertEqual((reply['message'], reply['next']), ('Build on your machine or build service, then upload the app.', 'frostline app add --help'))


class Minutes(unittest.TestCase):
    def test_any_whole_number(self):
        p = F.parser()
        for v in (1, 5, 30, 45, 90, 1440):
            self.assertEqual(p.parse_args(['up', 'X', '--minutes', str(v)]).minutes, v)
        self.assertIsNone(p.parse_args(['up', 'X']).minutes)   # not said: the app's recipe, else 23 (test_up_launch_settings)
        self.assertEqual(p.parse_args(['test', 'xctest', 'X', '--minutes', '30']).minutes, 30)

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
    def test_there_are_no_aliases(self):
        # one right way: a guessed word is not another name for a verb, it is refused with the command that does the job
        self.assertFalse(hasattr(CU, 'ALIASES') or hasattr(CU, 'canonical'))
        code, out, _ = run('list')
        self.assertEqual((code, last_json(out)['error']), (2, 'removed'))

    def test_unknown_verbs_say_what_to_run(self):
        for word, nxt, want in (('tap-text', 'tap --help', 'tap --text'), ('location', 'help', 'up NAME --location'), ('lok', 'look --help', 'look'),
                                ('statsu', 'status --help', 'status'), ('launch', 'up --help', 'up NAME'), ('info', 'status', ''),
                                ('sessions', 'device list', ''), ('kill', 'down --help', 'down'), ('files', 'state push --help', 'state push APP FILE'),
                                ('nothing-like-it', 'help', 'every verb')):
            code, out, _ = run(word)
            o = last_json(out)
            self.assertEqual((code, o['error']), (2, 'usage'), word)
            self.assertEqual(o['next'], 'frostline ' + nxt, word)
            self.assertIn(want, o['message'] + ' ' + o.get('hint', ''), word)
            self.assertNotIn('choose from', o['message'])
            self.assertLess(len(o['usage']), 120)

    def test_unknown_flags_say_what_to_pass(self):
        cases = ((['tap', '10', '10', '--ms', '400'], '--hold-ms MS'), (['status', '--session', 'a'], '--device NAME'), (['type', 'x', '--focus', 'Search'], 'tap LABEL'),
                 (['status', '--clear-state'], 'up, relaunch'), (['up', 'X', '--timeuot', '5'], '--timeout'),
                 (['down', '--native'], '--native is an option of: logs'))   # look and record have it too: the list grows with the stack
        for argv, want in cases:
            code, out, _ = run(*argv)
            o = last_json(out)
            self.assertEqual((code, o['error']), (2, 'usage'), argv)
            self.assertEqual(o['next'], f'frostline {argv[0]} --help')
            self.assertIn(want, o['hint'], argv)
            self.assertEqual(o['cmd'], argv[0])
            self.assertIn('usage: frostline %s' % argv[0], o['usage'])

    def test_a_word_that_names_a_device_is_answered_with_the_command_for_it(self) -> None:
        for argv, nxt in (
            (['down', 'phone1'], 'frostline --device phone1 down'),
            (['down', '--wait', 'phone1'], 'frostline --device phone1 down'),
            (['down', 'all'], 'frostline down --help'),   # --all ends the devices of others too
            (['logs', 'native'], 'frostline logs --native'),
            (['report', 'out'], 'frostline report --help'),
            (['down', 'phone1', 'phone2'], 'frostline down --help'),
            (['down', './My.app'], 'frostline down --help'),
            (['gc', 'all'], 'frostline gc --help'),
        ):
            said = CU.usage_extra(F.parser(), argv, 'unrecognized arguments: ' + ' '.join(w for w in argv[1:] if not w.startswith('-')))
            self.assertEqual(ERR.settled(said)['next'], nxt, argv)
        go = (HERE.parent.parent / 'go/cli/argparse/diagnostic.go').read_text()
        verbs = ', '.join(f'"{v}"' for v in CU.ON_ONE_DEVICE)
        self.assertIn(f'onOneDevice = []string{{{verbs}}}', go)

    def test_a_side_after_swipe_names_toward(self) -> None:
        """`d.swipe("up")` runs in a script, so agents type `frostline swipe up`"""
        for side in ('up', 'down', 'left', 'right'):
            code, out, _ = run('swipe', side, '--json')
            reply = last_json(out)
            self.assertEqual((code, reply['next']), (2, f'frostline swipe --toward {side}'))
            self.assertIn(f'did you mean --toward {side}?', reply['message'])
            self.assertEqual(reply['hint'], CU.WAY_OF_THE_FINGER)
        for argv in (['swipe', 'upwards'], ['swipe', '200', 'up']):
            self.assertNotIn('--toward ', last_json(run(*argv, '--json')[1])['message'])
        go = (HERE.parent.parent / 'go/cli/argparse/diagnostic.go').read_text()
        self.assertIn(f'wayOfTheFinger = "{CU.WAY_OF_THE_FINGER}"', go)

    def test_look_positional_path_points_to_out(self) -> None:
        for tail in (['PATH'], ['--image', 'my screen.png'], ['--', '-screen.png']):
            with self.subTest(tail=tail):
                code, out, _ = run('look', *tail)
                reply = last_json(out)
                self.assertEqual((code, reply['error'], reply['cmd']), (2, 'usage', 'look'))
                self.assertEqual(reply['next'], 'frostline look --out frostline-screen.png')
                self.assertEqual(reply['message'], 'look saves a file only with --out: `frostline look --out PATH` '
                                                   '(or `look --image` for inline JSON)')

        code, out, _ = run('look', '--unknown')
        self.assertEqual(code, 2)
        self.assertIn('unrecognized arguments: --unknown', last_json(out)['message'])

    def test_exact_is_gone(self):   # SURFACE-V2: a whole-label match is wait's default; its flag (census: delete) is not there
        p = F.parser()
        with self.assertRaises(SystemExit):
            p.parse_args(['wait', 'Done', '--exact'])

    def test_no_verb(self):
        code, out, _ = run('-v', '--timeout', '3')
        self.assertEqual(code, 2)


class Help(unittest.TestCase):
    def test_help_wins_over_positionals(self):
        self.assertTrue(CU.help_requested(['--name', 'x', '--help']))
        self.assertTrue(CU.help_requested(['-h']))
        self.assertFalse(CU.help_requested(['--', '--help']))
        self.assertFalse(CU.help_requested(['MyApp.app']))
        for verb in ('app add', 'up', 'look', 'record', 'state push'):
            code, out, _ = run(*verb.split(), '--help')
            self.assertEqual(code, 0, verb)
            self.assertIn('usage: frostline %s' % verb, out)

    def test_client_hands_help_over_before_staging(self):
        src = (HERE / 'frostline_client_main.py').read_text()
        self.assertLess(src.index('CU.help_requested(argv[1:])'), src.index("if argv and argv[0] == 'run' and argv[1:2] not in"))
        with tempfile.TemporaryDirectory() as d:   # a fake sudo that prints its argv: the client must reach it, not "no file"
            fake = Path(d) / 'frostline'
            fake.write_text('#!/bin/sh\necho "$@"\n')
            fake.chmod(0o755)
            code = ('import sys, runpy; sys.argv = ["frostline", "device", "trust", "--help"]; import os\n'
                    'sys.path.insert(0, %r); import frostline_client as C; C.BIN = %r; C.main()' % (str(HERE), str(fake)))
            p = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                               env=dict(os.environ, FROSTLINE_HOME=str(HERE.parent.parent)), timeout=30)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue(p.stdout.strip().endswith("device trust --help"), p.stdout)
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
        for must in ('up', 'down', 'tap', 'look', 'logs', 'doctor', 'setup', 'update', 'mcp'):
            self.assertIn(must, names)
        self.assertFalse([n for n in names if n.startswith('_')])
        self.assertNotIn('exec', names)
        self.assertNotIn('prewarm', names)
        up = next(v for v in o['verbs'] if v['name'] == 'up')
        mins = next(a for a in up['args'] if a['name'] == 'minutes')
        self.assertEqual((mins['min'], mins['max'], mins['default'], mins['unit']), (1, 1440, 23, 'min (wall)'))
        self.assertTrue(up['examples'])
        tap = next(v for v in o['verbs'] if v['name'] == 'tap')
        self.assertEqual(next(a for a in tap['args'] if a['name'] == 'hold_ms')['unit'], 'ms (app time)')
        self.assertEqual(o['exit_codes']['usage'], 2)
        self.assertNotIn('aliases', o)
        self.assertIn('app', o['units']['ms'].lower())
        for v in o['verbs']:   # no provenance, no suppressed option
            for a in v['args']:
                self.assertNotEqual(a.get('help'), '==SUPPRESS==')
        code, out, _ = run('help', 'tap', '--json')
        self.assertEqual([v['name'] for v in json.loads(out)['verbs']], ['tap'])

    def test_help_json_gives_every_verb_a_summary(self):   # DOGFOOD-1 #7; the human help --all is the Go front's (help_style_test.go)
        code, out, _ = run('help', '--json')
        self.assertEqual([v['name'] for v in json.loads(out)['verbs'] if not v.get('summary')], [])

    def test_update_takes_json(self):
        src = (HERE / 'frostline_update.py').read_text()
        self.assertIn("ap.add_argument('--json'", src)


if __name__ == '__main__':
    unittest.main()
