"""Doctor shows the namespace sudoers check on the host and after a failed launch."""
import argparse
import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import frostline_config as FC
import frostline_hostcheck as HC
from frostline_commands import host_reads as HR
from test_wait import F


class NamespaceDoctor(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = FC.Config(True, self.root, self.root / 'state', self.root / 'cache')
        self.helper = self.cfg.stack / 'tools/frostline_nsguard.py'
        self.helper.parent.mkdir(parents=True)
        self.helper.touch()

    def write_helper(self, abi: int) -> None:
        self.helper.write_text('class Refused(Exception): pass\n'
                               'def libc(): return None\n'
                               f'def landlock_abi(_): return {abi}\n')

    def test_probes_only_the_namespace_command_and_names_the_installer(self):
        with mock.patch.object(HC.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1)) as sudo:
            failed = HC.launch_namespace_check(self.cfg)
        self.assertEqual(sudo.call_args.args[0], ['/usr/bin/sudo', '-n', '-l', '/usr/bin/python3', '-B', str(self.helper),
                                                  'run', '--', '/usr/bin/env', 'true'])
        self.assertEqual(failed['status'], 'fail')
        self.assertIn('frostline_nsguard.py', failed['saw'])
        self.assertIn('sudo bash %s/install/install.sh --yes --kit /path/to/frostline-kit.tar --no-setup' % self.root, failed['fix'])
        self.write_helper(6)
        with mock.patch.object(HC.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            check = HC.launch_namespace_check(self.cfg)
        self.assertEqual(check['status'], 'ok')
        self.assertIn('cannot create or change mounts', check['saw'])

    def test_broken_installed_helper_recommends_reinstall(self) -> None:
        for broken in ('def broken(:\n', 'import missing_namespace_helper_dependency\n', ''):
            with self.subTest(broken=broken):
                self.helper.write_text(broken)
                with mock.patch.object(HC.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
                    check = HC.launch_namespace_check(self.cfg)
                self.assertEqual(check['status'], 'fail')
                self.assertIn('cannot load the installed namespace helper', check['saw'])
                self.assertEqual(check['fix'], 'reinstall the kit')

    def test_older_abi_warns_what_the_kernel_can_protect(self) -> None:
        self.write_helper(5)
        with mock.patch.object(HC.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            check = HC.launch_namespace_check(self.cfg)
        self.assertEqual(check['status'], 'warn')
        self.assertIn('private files and memory', check['saw'])
        self.assertIn('Signals to those processes are not blocked', check['saw'])
        self.assertIn('cannot create or change mounts', check['saw'])

    def test_plain_doctor_after_failed_launch_keeps_host_finding(self):
        run = self.root / 'run'
        run.mkdir()
        session = {'run': str(run), 'state': 'failed'}
        check = {'name': 'launch namespace', 'status': 'fail', 'saw': 'namespace helper refused', 'fix': 'installer'}
        with mock.patch.object(F, 'HUMAN', False), mock.patch.object(F, 'read_session', return_value=session), \
                mock.patch.object(HC, 'launch_namespace_check', return_value=check), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            report = HR.doctor(argparse.Namespace(run=None, stdout=False), F.CommandHost(vars(F)))
        self.assertEqual(report['host_checks'], [check])
        self.assertEqual(report['launch_namespace'], check)
        self.assertIn('runs', report)
