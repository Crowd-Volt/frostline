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
        yes = (['type', '--secret'], ['up', 'X', '--secrets', '-'], ['up', 'X', '--secrets=-'], ['test', 'flow', 'f.yaml', '--env-file', '-'],
               ['add', '-', '--from-name', 'A.app'], ['push-file', 'X', '-'], ['photos', 'add', '-'], ['mcp'],
               ['setup'], ['update', '--list'], ['_scrub'], ['_forward-agent', '--id', 'x', '--port', '8081'])   # the agent reads the laptop's frames
        no = (['status'], ['net', 'status'], ['up', 'X'], ['tap', '1', '2'], ['type', 'hello'], ['type', '--', '-'], ['type', '--', '--secret'],
              ['tap-label', '--', '-'], ['device', 'spawn', '--', '/usr/bin/xmllint', '-'], ['down'], ['logs', '--tail', '5'], ['up', 'X', '--secrets', 'f.json'], [])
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
                cmd = f'{sys.executable} -B -c {_q(code)} >/dev/null 2>&1; cat'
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
    def test_a_renamed_internal_step_keeps_its_lack_of_a_deadline(self) -> None:
        # `ls-prep` ran without one; its new name must not fall back to the generic 300 s
        self.assertIsNone(G.DEFAULT_S.get('_ls-prep', G.GENERIC_S))

    def test_every_public_verb_takes_the_hidden_deadline(self):
        p = F.parser()
        sub = next(a for a in p._actions if isinstance(a, argparse._SubParsersAction))
        parents = {'app', 'state', 'device', 'test', 'net', 'artifacts'}   # the words that introduce a path verb; each of their verbs takes it
        leaves = {'%s %s' % (name, leaf): lp for name in parents for leaf, lp in next(
            x for x in sub.choices[name]._actions if isinstance(x, argparse._SubParsersAction)).choices.items()}
        every = {**{k: v for k, v in sub.choices.items() if k not in parents}, **leaves}
        missing = [n for n, sp in every.items()
                   if not n.startswith('_') and n != 'help' and not any('--deadline' in x.option_strings for x in sp._actions)]
        self.assertEqual(missing, [])
        # one hidden global: declared once (add_timeouts), never shown, and no per-verb --timeout alias of it is left
        for name, sp in every.items():
            for action in sp._actions:
                if '--deadline' in action.option_strings:
                    self.assertIs(action.help, argparse.SUPPRESS, name)
                    self.assertEqual(action.option_strings, ['--deadline'], name)
        self.assertEqual(p.parse_args(['device', 'list', '--deadline', '7']).deadline, 7.0)
        self.assertEqual(p.parse_args(['status', '--deadline', '7']).deadline, 7.0)
        self.assertEqual(p.parse_args(['down', '--timeout', '7']).timeout, 7.0)   # its own, unchanged
        self.assertIsNone(p.parse_args(['down']).deadline)
        with self.assertRaises(SystemExit):
            p.parse_args(['status', '--timeout', '7'])

    def test_a_hidden_job_is_bounded_by_whoever_starts_it(self) -> None:
        """Lab 7, 12-03: `_cache-build` was stopped at the public verbs' 300 s (#1952) and left its order recording on
        bgcache for that launch's own bound. The two hidden names that were public verbs keep their limits."""
        for name in ('_cache-build', '_cache-kick', '_order-check', '_views-gc', '_scrub'):
            self.assertIsNone(G.limit_s(argparse.Namespace(cmd=name)), name)
        self.assertEqual((G.limit_s(argparse.Namespace(cmd='_ocr')), G.limit_s(argparse.Namespace(cmd='_prewarm'))), (120, 300))
        self.assertEqual(G.limit_s(argparse.Namespace(cmd='look')), G.GENERIC_S)

    def test_defaults(self):
        p = F.parser()
        self.assertEqual(G.limit_s(p.parse_args(['status'])), 30)
        self.assertEqual(G.limit_s(p.parse_args(['tap', '1', '2'])), 60 + 2 * 0.08)
        self.assertEqual(G.limit_s(p.parse_args(['tap', '1', '2', '--hold-ms', '20000']), time_scale=8), 60 + 2 * 20 * 8)
        self.assertEqual(G.limit_s(p.parse_args(['swipe', '1', '2', '3', '4', '--hold-ms', '20000'])), 60 + 2 * 20.3)
        self.assertEqual(G.limit_s(p.parse_args(['swipe', '1', '2', '3', '4', '4000']), time_scale=16), 60 + 2 * 4 * 16)
        self.assertIsNone(G.limit_s(p.parse_args(['test', 'xctest', 'X'])))
        self.assertIsNone(G.limit_s(p.parse_args(['test', 'flow', 'f.yaml'])))
        self.assertEqual(G.limit_s(p.parse_args(['test', 'flow', 'f.yaml', '--deadline', '90'])), 90)
        self.assertIsNone(G.limit_s(p.parse_args(['up', 'X'])))   # up obeys its own --timeout

    def test_expired_message(self):
        e = G.Expired('tap', 60, False)
        self.assertIn('tap did not finish within 60 s (wall time)', e.message())
        self.assertIn('left as they are', e.message())
        self.assertEqual(e.next().said()['next'], 'frostline status')
        self.assertIn('--deadline 240', e.next().said()['hint'])   # DOGFOOD-2 N7: the hard limit's own name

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
        code = ('import sys, time, json; sys.argv = ["frostline", "status", "--deadline", "0.3"]; sys.path.insert(0, %r)\n'
                'import frostline_core as F\n'
                'from dataclasses import replace\nfrom frostline_commands import registry\nregistry.COMMANDS = tuple(replace(command, handler=lambda *_: time.sleep(10)) if command.name == "status" else command for command in registry.COMMANDS)\n'
                'F.main()' % str(HERE))
        p = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, FROSTLINE_OUTPUT='json'), timeout=30)
        self.assertEqual(p.returncode, 5, p.stdout + p.stderr)
        o = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual((o['error'], o['cmd'], o['timeout_s'], o['timeout_from']), ('timeout', 'status', 0.3, '--deadline'))
        self.assertIn('did not finish within 0.3 s', o['message'])
        self.assertIn('frostline status', o['next'])


if __name__ == '__main__':
    unittest.main()
