"""Doctor shows the namespace sudoers check on the host and after a failed launch."""
import argparse
import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_wait import F
import frostline_config as FC
import frostline_hostcheck as HC


class NamespaceDoctor(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = FC.Config(True, self.root, self.root / 'state', self.root / 'cache')
        self.helper = self.cfg.stack / 'tools/frostline_nsguard.py'
        self.helper.parent.mkdir(parents=True)
        self.helper.touch()

    def test_probes_only_the_namespace_command_and_names_the_installer(self):
        with mock.patch.object(HC.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1)) as sudo:
            failed = HC.launch_namespace_check(self.cfg)
        self.assertEqual(sudo.call_args.args[0], ['/usr/bin/sudo', '-n', '-l', '/usr/bin/python3', '-B', str(self.helper),
                                                  'run', '--', '/usr/bin/env', 'true'])
        self.assertEqual(failed['status'], 'fail')
        self.assertIn('frostline_nsguard.py', failed['saw'])
        self.assertIn('sudo bash %s/install/install.sh --yes --kit /path/to/frostline-kit.tar --no-setup' % self.root, failed['fix'])
        with mock.patch.object(HC.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            self.assertEqual(HC.launch_namespace_check(self.cfg)['status'], 'ok')

    def test_plain_doctor_after_failed_launch_keeps_host_finding(self):
        run = self.root / 'run'
        run.mkdir()
        session = {'run': str(run), 'state': 'failed'}
        check = {'name': 'launch namespace', 'status': 'fail', 'saw': 'namespace helper refused', 'fix': 'installer'}
        with mock.patch.object(F, 'HUMAN', False), mock.patch.object(F, 'read_session', return_value=session), \
                mock.patch.object(HC, 'launch_namespace_check', return_value=check), contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            F.cmd_doctor(argparse.Namespace(run=None, stdout=False))
        report = json.loads(out.getvalue().splitlines()[-1])
        self.assertEqual(report['host_checks'], [check])
        self.assertIn('runs', report)
