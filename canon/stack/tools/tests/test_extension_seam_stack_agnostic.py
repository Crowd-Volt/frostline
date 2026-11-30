"""Compare built apps and verify the framework-agnostic CLI help.

Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_extension_seam_stack_agnostic
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

TOOLS_DIR = Path(__file__).resolve().parents[1]
KIT_DIR = TOOLS_DIR.parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-seam2-'))
sys.dont_write_bytecode = True

_UMASK = []


def setUpModule():
    # Tests write project.yaml fixtures whose permission check refuses group/world-writable files under umask 002.
    # Refusal tests explicitly chmod their own fixtures.
    _UMASK.append(os.umask(0o022))


def tearDownModule():
    if _UMASK:
        os.umask(_UMASK.pop())


class StackAgnosticHelpSurface(unittest.TestCase):
    """Top-level & default `--help` for core verbs carry zero RN/Metro jargon while keeping Metro flags functional."""

    JARGON_RE = re.compile(r'\b(metro|react native|expo)\b', re.IGNORECASE)

    def _run_cli(self, *args):
        with tempfile.TemporaryDirectory() as state:
            env = dict(os.environ, FROSTLINE_HOME=str(TOOLS_DIR.parent), FROSTLINE_STATE=state)
            p = subprocess.run([sys.executable, '-B', str(TOOLS_DIR / 'frostline.py'), *args],
                               capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env, timeout=30)
            return p.returncode, p.stdout, p.stderr

    def test_default_help_has_zero_rn_metro_jargon_and_no_suppress_leak(self):
        for argv in (('--help',), ('up', '--help'), ('add', '--help')):
            with self.subTest(argv=argv):
                rc, out, err = self._run_cli(*argv)
                self.assertEqual(rc, 0, err)
                self.assertNotIn('==SUPPRESS==', out)
                self.assertIsNone(self.JARGON_RE.search(out), f'RN/Metro jargon leaked in {argv}: {out}')

    def test_generated_help_is_framework_agnostic(self) -> None:
        rc, out, err = self._run_cli('help', '--json')
        self.assertEqual(rc, 0, err)
        self.assertTrue(json.loads(out)['verbs'])
        self.assertIsNone(self.JARGON_RE.search(out))

    def test_forward_usage_error_is_framework_agnostic(self) -> None:
        rc, out, err = self._run_cli('_forward-agent', '--id', 'x', '--port', '8081', '--json')
        self.assertEqual(rc, 2, err)
        error = json.loads(out)
        self.assertEqual(error['error'], 'permission')
        self.assertIn('frostline --device NAME forward 8081', error['next'])
        self.assertIsNone(self.JARGON_RE.search(out))

    def test_first_hour_is_framework_agnostic(self) -> None:
        for args in ((), ('--json',)):
            with self.subTest(args=args):
                rc, out, err = self._run_cli('help', 'first-hour', *args)
                self.assertEqual(rc, 0, err)
                self.assertIsNone(self.JARGON_RE.search(out), out)

    def test_packager_flags_and_the_reload_verb_are_gone_from_core(self):
        argv = sys.argv
        sys.argv = ['frostline']
        try:
            import frostline_core as FL
            p = FL.parser()
        finally:
            sys.argv = argv
        for words in (['up', 'MyApp', '--metro-url', '127.0.0.1:8081'], ['up', 'MyApp', '--metro'], ['restart-app']):
            with self.subTest(words=words), mock.patch('sys.stderr'), self.assertRaises(SystemExit):
                p.parse_args(words)
        rc, out, err = self._run_cli('dev', '--metro-url', '127.0.0.1:8081')
        self.assertEqual(rc, 2, err)

    def test_add_refuses_retired_packager_options(self) -> None:
        rc, out, err = self._run_cli('add', 'MyApp.app', '--metro-url', '127.0.0.1:8081')
        self.assertEqual(rc, 2, err)
        self.assertEqual(json.loads(out)['error'], 'usage')

    def test_skill_md_stays_under_cap(self):
        self.assertLessEqual(len((KIT_DIR / 'docs/agent/SKILL.md').read_bytes()), 12000)


class PlantedBugMutationChecks(unittest.TestCase):
    """Planted-bug mutation checks proving our security and compatibility tests genuinely fail on regressions."""

    def test_mutation_4_default_help_metro_jargon_leak_is_caught(self):
        """Planted bug: injecting Metro jargon into default help output is caught by StackAgnosticHelpSurface."""
        case = StackAgnosticHelpSurface('test_default_help_has_zero_rn_metro_jargon_and_no_suppress_leak')
        with mock.patch.object(case, 'subTest', side_effect=lambda **_: mock.MagicMock()), \
                mock.patch.object(case, '_run_cli', return_value=(0, 'usage: frostline dev --metro Metro packager', '')), \
                self.assertRaises(AssertionError):
            case.test_default_help_has_zero_rn_metro_jargon_and_no_suppress_leak()

if __name__ == '__main__':
    unittest.main()
