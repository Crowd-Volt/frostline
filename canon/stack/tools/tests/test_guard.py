"""tooling lane (TOOLING-GAP-AUDIT wrong defaults 1 and 2): the CLI reads stdin only for the verbs that need it, and every
verb takes --timeout, has a default and stops with a clear timeout error.
Run: python3 -m unittest canon/stack/tools/tests/test_guard.py"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-guard-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_guard as G  # noqa: E402


class Stdin(unittest.TestCase):
    def test_which_commands_read_stdin(self):
        yes = (['type', '--secret'], ['up', 'X', '--secrets', '-'], ['up', 'X', '--secrets=-'], ['flow', 'f.yaml', '--env-file', '-'],
               ['add', '-', '--from-name', 'A.app'], ['push-file', 'X', '-'], ['photos', 'add', '-'], ['mcp'], ['exec', 'ls'],
               ['setup'], ['update', '--list'], ['_scrub'], ['forward', 'agent', '--id', 'x', '--port', '8081'])   # the agent reads the laptop's frames
        no = (['status'], ['forward', 'ls'], ['forward', 'address'], ['up', 'X'], ['tap', '1', '2'], ['type', 'hello'], ['type', '--', '-'], ['type', '--', '--secret'],
              ['tap-label', '--', '-'], ['down'], ['logs', '--tail', '5'], ['up', 'X', '--secrets', 'f.json'], [])
        for argv in yes:
            self.assertTrue(G.needs_stdin(argv), argv)
        for argv in no:
            self.assertFalse(G.needs_stdin(argv), argv)

    def _after(self, argv, fake_sudo=False):
        """run `frostline ARGV; cat` with a 3-line script on stdin: what is left for the next command"""
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, FROSTLINE_OUTPUT='json')
            if fake_sudo:   # the installed route: a sudo that relays stdin (use_pty), here one that just eats it
                fake = Path(d) / 'sudo'
                fake.write_text('#!/bin/sh\ncat >/dev/null\necho handed\n')
                fake.chmod(0o755)
                code = ('import sys; sys.argv = ["frostline"] + %r; sys.path.insert(0, %r)\n'
                        'import frostline_client as C; C.SUDO = %r; C.main()' % (argv, str(HERE), str(fake)))
                env['FROSTLINE_HOME'] = str(HERE.parent.parent)
                cmd = '%s -B -c %s >/dev/null 2>&1; cat' % (sys.executable, _q(code))
            else:   # the CLI itself: a child that reads stdin stands for ssh / a helper the verb starts
                code = ('import sys, subprocess; sys.argv = ["frostline"] + %r; sys.path.insert(0, %r)\n'
                        'import frostline_core as F, frostline_guard as G; G.detach_stdin(F.ARGV); subprocess.run(["cat"], stdout=subprocess.DEVNULL)'
                        % (argv, str(HERE)))
                cmd = '%s -B -c %s >/dev/null 2>&1; cat' % (sys.executable, _q(code))
            p = subprocess.run(['bash', '-c', cmd], input='one\ntwo\nthree\n', capture_output=True, text=True, env=env, timeout=60)
            return p.stdout

    def test_cli_children_do_not_eat_the_script(self):
        self.assertEqual(self._after(['status']), 'one\ntwo\nthree\n')
        self.assertEqual(self._after(['type', '--secret']), '')   # this one is meant to read it

    def test_installed_client_does_not_feed_sudo(self):
        self.assertEqual(self._after(['status'], fake_sudo=True), 'one\ntwo\nthree\n')
        self.assertEqual(self._after(['tap', '10', '10'], fake_sudo=True), 'one\ntwo\nthree\n')


def _q(s):
    return "'" + s.replace("'", "'\\''") + "'"


class Timeout(unittest.TestCase):
    def test_every_public_verb_takes_timeout(self):
        p = F.parser()
        sub = next(a for a in p._actions if isinstance(a, argparse._SubParsersAction))
        missing = [n for n, sp in sub.choices.items() if not n.startswith('_') and n != 'help'
                   and not any('--timeout' in x.option_strings for x in sp._actions)]
        self.assertEqual(missing, [])
        self.assertEqual(p.parse_args(['status', '--timeout', '7']).hard_timeout, 7.0)
        self.assertEqual(p.parse_args(['down', '--timeout', '7']).timeout, 7.0)   # its own, unchanged
        self.assertFalse(hasattr(p.parse_args(['down']), 'hard_timeout'))

    def test_defaults(self):
        p = F.parser()
        self.assertEqual(G.limit_s(p.parse_args(['status'])), 30)
        self.assertEqual(G.limit_s(p.parse_args(['tap', '1', '2'])), 60 + 2 * 0.08)
        self.assertEqual(G.limit_s(p.parse_args(['tap', '1', '2', '--hold', '20000']), time_scale=8), 60 + 2 * 20 * 8)
        self.assertEqual(G.limit_s(p.parse_args(['swipe', '1', '2', '3', '4', '--hold', '20s'])), 60 + 2 * 20.3)
        self.assertEqual(G.limit_s(p.parse_args(['swipe', '1', '2', '3', '4', '4000']), time_scale=16), 60 + 2 * 4 * 16)
        self.assertIsNone(G.limit_s(p.parse_args(['test', 'X'])))
        self.assertIsNone(G.limit_s(p.parse_args(['flow', 'f.yaml'])))
        self.assertEqual(G.limit_s(p.parse_args(['flow', 'f.yaml', '--timeout', '90'])), 90)
        self.assertIsNone(G.limit_s(p.parse_args(['up', 'X'])))   # up obeys its own --timeout

    def test_expired_message(self):
        e = G.Expired('tap', 60, False)
        self.assertIn('tap did not finish within 60 s (wall time)', e.message())
        self.assertIn('left as they are', e.message())
        self.assertIn('frostline status', e.next())
        self.assertIn('--deadline 240', e.next())   # DOGFOOD-2 N7: the hard limit's own name

    def test_arm_fires_through_a_broad_except(self):
        t0 = time.time()
        with self.assertRaises(G.Expired):
            disarm = G.arm('status', 0.2, True)
            try:
                try:
                    time.sleep(5)
                except Exception:   # noqa: BLE001 - what verbs do around their work
                    self.fail('swallowed')
            finally:
                disarm()
        self.assertLess(time.time() - t0, 2)

    def test_main_reports_timeout(self):
        code = ('import sys, time, json; sys.argv = ["frostline", "status", "--timeout", "0.3"]; sys.path.insert(0, %r)\n'
                'import frostline_core as F\n'
                'from dataclasses import replace\nfrom frostline_commands import registry\nregistry.COMMANDS = tuple(replace(command, handler=lambda *_: time.sleep(10)) if command.name == "status" else command for command in registry.COMMANDS)\n'
                'F._owner_gate = lambda *a, **k: None\n'
                'F.main()' % str(HERE))
        p = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, FROSTLINE_OUTPUT='json'), timeout=30)
        self.assertEqual(p.returncode, 5, p.stdout + p.stderr)
        o = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual((o['error'], o['cmd'], o['timeout_s'], o['timeout_from']), ('timeout', 'status', 0.3, '--timeout'))
        self.assertIn('did not finish within 0.3 s', o['message'])
        self.assertIn('frostline status', o['next'])


if __name__ == '__main__':
    unittest.main()
