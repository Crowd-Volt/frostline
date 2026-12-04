"""A full relaunch has cfprefsd write its preferences before the app is killed (DisplayHost then stops its daemons), through the
core the teardown of `down` uses. The functions are run.py's own, taken from its source."""

import ast
import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

RUN = Path(__file__).resolve().parents[4] / 'runtime/demoapp-launch/run.py'
SOURCE = RUN.read_text()
TREE = ast.parse(SOURCE)


def flush():
    fn = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == 'relaunch_flush_prefs')
    ns = {'os': os, 'subprocess': subprocess, 'contextlib': contextlib}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(RUN), 'exec'), ns)
    return ns['relaunch_flush_prefs']


class RelaunchFlushTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / 'libexec').mkdir()
        self.calls = self.home / 'calls'
        self.core('echo "cfprefsd flush: written in 2 ms"')
        env = dict(os.environ, FROSTLINE_HOME=str(self.home), FROSTLINE_STATE='/state')
        env.pop('FROSTLINE_CFPREFS_FLUSH', None)
        self.addCleanup(os.environ.update, dict(os.environ))
        self.addCleanup(os.environ.clear)
        os.environ.clear()
        os.environ.update(env)

    def core(self, body: str) -> None:
        core = self.home / 'libexec/frostline-core'
        core.write_text('#!/bin/sh\necho "$@" >> %s\n%s\n' % (self.calls, body))
        core.chmod(0o755)

    def run_flush(self) -> str:
        err = io.BytesIO()
        flush()(Path('/state/dn-1/p'), err)
        return err.getvalue().decode()

    def test_the_core_is_asked_for_this_device_and_its_answer_kept(self) -> None:
        self.assertEqual(self.run_flush(), 'frostline-prefs cfprefsd flush: written in 2 ms\n')
        self.assertEqual(self.calls.read_text(), 'flush-prefs /state /state/dn-1/p\n')

    def test_a_failed_or_missing_core_never_stops_the_relaunch(self) -> None:
        self.core('echo "cfprefsd flush: not done after 3000 ms: no flusher"; exit 1')
        self.assertIn('not done after 3000 ms', self.run_flush())
        (self.home / 'libexec/frostline-core').unlink()
        self.assertEqual(self.run_flush(), '')   # no core at all: nothing raised

    def test_the_switch_and_a_source_tree_flush_nothing(self) -> None:
        os.environ['FROSTLINE_CFPREFS_FLUSH'] = 'off'
        self.assertEqual(self.run_flush(), '')
        del os.environ['FROSTLINE_CFPREFS_FLUSH'], os.environ['FROSTLINE_HOME']
        self.assertEqual(self.run_flush(), '')
        self.assertFalse(self.calls.exists())

    def test_the_full_relaunch_flushes_before_it_kills_the_app(self) -> None:
        loop = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == '_generations')
        calls = sorted((n.lineno, n.func.id) for n in ast.walk(loop) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                       and n.func.id in ('relaunch_flush_prefs', 'relaunch_kill_app'))
        self.assertEqual([name for _, name in calls], ['relaunch_flush_prefs', 'relaunch_kill_app'])


if __name__ == '__main__':
    unittest.main()
