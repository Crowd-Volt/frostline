"""Doctor shows the device namespace check on the host and after a failed launch."""
import argparse
import contextlib
import io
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

    def test_asks_the_kernel_only_and_runs_no_command(self):
        self.write_helper(6)
        with mock.patch.object(HC.subprocess, 'run') as run:
            check = HC.launch_namespace_check(self.cfg)
        run.assert_not_called()
        self.assertEqual(check['status'], 'ok')
        self.assertIn('scopes signals', check['saw'])

    def test_broken_installed_helper_recommends_reinstall(self) -> None:
        for broken in ('def broken(:\n', 'import missing_namespace_helper_dependency\n', ''):
            with self.subTest(broken=broken):
                self.helper.write_text(broken)
                check = HC.launch_namespace_check(self.cfg)
                self.assertEqual(check['status'], 'fail')
                self.assertIn('cannot load the installed namespace helper', check['saw'])
                self.assertEqual(check['fix'], 'reinstall the kit')

    def test_a_machine_that_cannot_hold_the_devices_walls_is_told(self) -> None:
        import frostline_config as FC
        nft, why = self.root / 'nft', self.root / 'local-wall.why'
        nft.write_text('')
        nft.chmod(0o755)

        def look() -> tuple[str, str]:
            check = HC.device_walls_check(self.cfg, str(self.root))
            assert check
            self.assertEqual(check['fix'] is None, check['status'] == 'ok')
            return check['status'], check['saw']

        with mock.patch.object(HC, 'NFT', str(nft)):
            status, saw = look()   # the service has written nothing yet
            self.assertEqual(status, 'ok')
            self.assertIn("an app's localhost is this machine, as in Apple's simulator (frostline up --own-localhost", saw)
            with mock.patch.object(FC, 'account_own_localhost', return_value=True):
                self.assertIn('your account gives every launch a localhost of its own (~/.config/frostline/own-localhost)', look()[1])
            why.write_text('Refused: nft: Operation not permitted')
            status, saw = look()
            self.assertEqual(status, 'warn')
            self.assertEqual(saw, "a device can reach this machine's local services (databases, dev servers, debug ports), though it asked for a localhost of its own: Refused: nft: Operation not permitted")
            (self.root / 'cloud-guard.why').write_text('Refused: no table')
            self.assertIn("Operation not permitted; a device can reach the addresses where a cloud answers with this machine's identity: Refused: no table", look()[1])
            (self.root / 'cloud-guard.why').write_text('')   # as the service does when it is mended
            why.write_text('')
            self.assertEqual(look()[0], 'ok')
            nft.unlink()
            status, saw = look()
        self.assertEqual(status, 'warn')
        self.assertEqual(saw, "nftables is not installed: a device can reach the addresses where a cloud answers with this machine's identity, and up --own-localhost starts nothing")
        self.assertIsNone(HC.device_walls_check(mock.Mock(installed=False)))

    def test_doctor_reads_what_the_service_writes(self) -> None:
        """the two files, and nftables' place, are the service's"""
        import frostline_nsd as N
        self.assertEqual({str(Path(N.proto.RUN_DIR) / name) for name in HC.WALLS}, {N.LOCAL_WHY, N.CLOUD_WHY})
        self.assertEqual(HC.NFT, N.FORWARD_NFT)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(N, 'forwards_guarded', return_value=False), contextlib.redirect_stderr(io.StringIO()):
            N.keep_table(lambda _: True, d + '/x.why', 'words', 'a/start')
            self.assertEqual(Path(d, 'x.why').stat().st_mode & 0o777, 0o644)

    def test_an_older_abi_fails_as_every_device_refuses_there(self) -> None:
        # frostline_nsd.py prepare_tree refuses every device below Landlock ABI 6 (MEASURED 12-18 on 6.8), so doctor fails too
        self.write_helper(5)
        check = HC.launch_namespace_check(self.cfg)
        self.assertEqual(check['status'], 'fail')
        self.assertIn('Landlock ABI 5: every device refuses', check['saw'])
        self.assertTrue(check['fix'])

    def test_plain_doctor_after_failed_launch_keeps_host_finding(self):
        # `doctor` is this machine's check whatever the last launch did (a run is explained by `autopsy`): the finding stays a row
        run = self.root / 'run'
        run.mkdir()
        session = {'run': str(run), 'state': 'failed'}
        check = {'name': 'launch namespace', 'status': 'fail', 'saw': 'namespace helper refused', 'fix': 'installer'}
        with mock.patch.object(F, 'HUMAN', False), mock.patch.object(F, 'read_session', return_value=session), \
                mock.patch.object(F, 'selftest_checks', return_value=({}, [])), \
                mock.patch.object(HC, 'launch_namespace_check', return_value=check), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            report = HR.doctor(argparse.Namespace(run=None, stdout=False), F.CommandHost(vars(F)))
        self.assertIn(check, report['checks'])  # ty: ignore[invalid-argument-type]
        self.assertEqual(report['status'], 'fail')
        self.assertFalse(report['ok'])
