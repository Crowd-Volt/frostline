"""r28: an update keeps `frostline run`'s sandbox. install.sh notes the sandbox copy in the old kit before the move to PREFIX.prev
and reinstalls it from the new kit afterwards; a failure warns and never stops the update. Runs unprivileged, with the installer's
two functions cut out of install.sh and the helpers (doit, ok, warn, would) and the command stubbed."""
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / 'kit/install.sh'


def funcs():
    t = INSTALL.read_text()
    out = []
    for name in ('sbx_note', 'sbx_restore'):
        m = re.search(r'^%s\(\) \{\n.*?^\}\n' % name, t, re.S | re.M)
        assert m, '%s not found in install.sh' % name
        out.append(m.group(0))
    return '\n'.join(out)


class SandboxReinstall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        (self.t / 'opt/bin').mkdir(parents=True)
        self.calls = self.t / 'calls'
        self.wrap = self.t / 'frostline'
        self.mark = self.t / 'etc/frostline/sandbox-reinstall'

    def tearDown(self):
        self.tmp.cleanup()

    def make_wrap(self, rc):
        self.wrap.write_text('#!/bin/sh\necho "$@" >> %s\nexit %d\n' % (self.calls, rc))
        self.wrap.chmod(0o755)

    def run_fn(self, call, phase='apply', rc=0, had_copy=False, link=False):
        self.make_wrap(rc)
        bw = self.t / 'opt/bin/frostline-bwrap'
        if had_copy:
            if link:
                os.symlink('/usr/bin/bwrap', bw)
            else:
                bw.write_text('bwrap')
        script = '\n'.join([
            'set -euo pipefail',
            'PREFIX=%s/opt; SBX_HAD=0; SBX_MARK=%s; PHASE=%s; WRAP=%s; LOG=%s/log' % (self.t, self.mark, phase, self.wrap, self.t),
            'doit() { local d="$1"; shift; if [ "$PHASE" != apply ]; then echo "WOULD $d"; return 0; fi; "$@"; }',
            'ok() { echo "OK $1"; }; warn() { echo "WARN $1: $2"; }; would() { echo "WOULD $1"; }',
            funcs(), call])
        return subprocess.run(['bash', '-c', script], capture_output=True, text=True)

    def test_note_then_restore_runs_the_install_and_clears_the_marker(self):
        r = self.run_fn('sbx_note; rm -rf "$PREFIX/bin"; sbx_restore', had_copy=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls.read_text().split(), ['sandbox', 'install'])
        self.assertFalse(self.mark.exists())
        self.assertIn('OK The sandbox', r.stdout)

    def test_no_copy_no_marker_does_nothing(self):
        r = self.run_fn('sbx_note; sbx_restore')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.calls.exists())
        self.assertFalse(self.mark.exists())
        self.assertNotIn('sandbox', r.stdout.lower())

    def test_a_linked_copy_is_not_a_sandbox(self):
        r = self.run_fn('sbx_note; sbx_restore', had_copy=True, link=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.calls.exists())

    def test_failure_warns_names_the_command_and_keeps_the_marker(self):
        r = self.run_fn('sbx_note; sbx_restore; echo done', rc=1, had_copy=True)
        self.assertEqual(r.returncode, 0, r.stderr)   # the update goes on
        self.assertIn('WARN The sandbox', r.stdout)
        self.assertIn('sudo frostline sandbox install', r.stdout)
        self.assertIn('done', r.stdout)
        self.assertTrue(self.mark.exists())

    def test_a_resumed_run_with_only_the_marker_restores(self):
        self.mark.parent.mkdir(parents=True)
        self.mark.write_text('')
        r = self.run_fn('sbx_note; sbx_restore')   # the old kit is gone: only the marker remains
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls.read_text().split(), ['sandbox', 'install'])
        self.assertFalse(self.mark.exists())

    def test_check_mode_reports_and_changes_nothing(self):
        r = self.run_fn('sbx_note; sbx_restore', phase='check', had_copy=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('WOULD The sandbox', r.stdout)
        self.assertFalse(self.calls.exists())
        self.assertFalse(self.mark.exists())

    def test_the_marker_is_written_before_the_old_kit_moves_and_restore_comes_after_the_command(self):
        t = INSTALL.read_text()
        self.assertLess(t.index('\n  sbx_note'), t.index('doit "Old kit to'))
        self.assertGreater(t.index('\nsbx_restore   #'), t.index('doit "The frostline command"'))
        self.assertLess(t.index('\nsbx_restore   #'), t.index('# ---- 8. runtime'))


if __name__ == '__main__':
    unittest.main()
