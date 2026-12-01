"""lab 5 r25 (review 18/19, root's eighth and ninth reads): the narrow #797 points.

- `forward-guard --uninstall-units` is NOT reachable through the service account's sudo line any more: the teardown moved
  to the installer-only `frostline_guard_uninstall.py`, which no sudoers entry names. The helper that the service
  account's line covers now refuses the old verb and points at the installer.
- every step of the teardown is a HARD STOP: a failed stop/disable removes nothing, drops nothing and names the unit
  that is still active; a failed unlink or daemon-reload stops before the table; an absent guard table is only ever
  concluded from a successful `nft list tables`, never from error text.
- the final verification FAILS CLOSED: a unit state that cannot be read is an error, and the table must be confirmed
  absent by a successful listing, not assumed from a successful delete.

review 21 (root's twelfth read): the sudoers coverage test PARSES the call sites (ast for Python, one documented pattern
for the shell) and compares (verb, argument pattern) sets with the installer's grants in both directions; the rc-4
contract for a unit file unlinked then reloaded (systemd 255.4) is accepted as stated.
"""
import contextlib
import io
import os
import subprocess
import sys
import tempfile

_TEMP_DIRS = []
def _tmpdir(prefix='tmp'):
    d = tempfile.mkdtemp(prefix=prefix)
    _TEMP_DIRS.append(d)
    return d
import atexit as _atexit


@_atexit.register
def _clean_tmp_dirs():
    import shutil as _sh
    for d in _TEMP_DIRS:
        _sh.rmtree(d, ignore_errors=True)
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, '..')
KIT = os.path.join(HERE, '..', '..', 'kit')
sys.path.insert(0, TOOLS)
import frostline_forward_lease as FL  # noqa: E402
import frostline_mount as MOUNT  # noqa: E402


class UninstallEntryPoint(unittest.TestCase):
    """review 19: the teardown is installer-only; the helper the service account's sudo line covers cannot run it"""

    def test_the_helper_refuses_the_old_verb_and_names_the_installer(self):
        printed = io.StringIO()
        with mock.patch.object(MOUNT.os, 'geteuid', lambda: 0), \
             mock.patch.object(MOUNT, 'host_namespace', lambda: self.fail('the refused verb must not reach the namespace')), \
             contextlib.redirect_stdout(printed):
            rc = MOUNT.main(['forward-guard', '--uninstall-units'])
        self.assertEqual(rc, 1)
        self.assertIn('frostline_guard_uninstall.py', printed.getvalue())   # the refusal names the one way in
        self.assertIn('install.sh --uninstall', printed.getvalue())

    def test_forward_run_never_enters_the_host_mount_namespace(self) -> None:
        """the forward broker's unit has no CAP_SYS_PTRACE, so root there cannot stat /proc/1/ns/mnt: a forward touches no mount, and
        the namespace check must not stand in front of it (measured on lab 5); every other verb still enters it"""
        entered = []
        with mock.patch.object(MOUNT.os, 'geteuid', lambda: 0), \
             mock.patch.object(MOUNT, 'host_namespace', lambda: entered.append(1)), \
             mock.patch.object(MOUNT, 'state_root', lambda: '/state'), \
             mock.patch.dict(os.environ, {'SUDO_UID': '1000'}), \
             mock.patch.object(FL, 'run', lambda *args: 0):
            self.assertEqual(MOUNT.main(['forward-run', '--id', 'x', '--port', '8081']), 0)
            self.assertEqual(entered, [])
            with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                MOUNT.main(['mount-none-such'])
        self.assertEqual(entered, [1])

    def test_the_installer_only_script_refuses_a_non_root_caller(self):
        script = Path(TOOLS, 'frostline_guard_uninstall.py')
        p = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn('permission', p.stdout)
        self.assertIn('install.sh --uninstall', p.stdout)

class HardStops(unittest.TestCase):
    """review 18: each failed step stops the sequence and reports what is still there"""

    def fake(self, rows=None, rules_raise=None, names=None, listing_raise=None, drop_works=True):
        class Fake(FL.Firewall):
            def __init__(self):
                super().__init__(nft='/nonexistent/nft', lock=os.path.join(_tmpdir(), 'lock'))
                self.rows, self.scripts = rows or [], []
                self.dropped = False

            def rules(self):
                if self.dropped:
                    raise FL.Refused('forward-firewall', 'nft: No such file or directory')
                if rules_raise:
                    raise FL.Refused('forward-firewall', rules_raise)
                return self.rows

            def ipv6_table_present(self) -> bool:
                return False

            def table_names(self):
                if self.dropped:
                    return []
                if listing_raise:
                    raise FL.Refused('forward-firewall', listing_raise)
                return [FL.TABLE] if names is None else names

            def run(self, args, script=None):
                self.scripts.append(list(args))
                if args[:2] == ['delete', 'table'] and drop_works:
                    self.dropped = True
                return ''
        return Fake()

    def runner(self, calls, fail_disable=None, active=()):
        def run(argv):
            calls.append(list(argv))
            if 'disable' in argv and argv[-1] == (fail_disable or ''):
                return 1, ''
            if 'is-active' in argv:
                return (0, 'active') if argv[-1] in active else (3, 'inactive')
            if 'is-enabled' in argv:
                return 1, 'disabled'
            return 0, ''
        return run

    def test_a_failed_stop_removes_nothing_drops_nothing_and_names_the_unit(self):
        fw = self.fake(rows=[('fwd_in', 1, FL.GUARD)])
        d = _tmpdir()
        (Path(d) / 'a.service').write_text('x')
        calls = []
        with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
            out = FL.guard_uninstall_units(units=('a.service',), unit_dir=d,
                                           runner=self.runner(calls, fail_disable='a.service', active={'a.service'}))
        self.assertFalse(out['ok'])
        self.assertIn('a.service', out['error'])
        self.assertIn('active', out['error'])                  # the unit that is still active is named
        self.assertEqual(out['units_removed'], [])
        self.assertFalse(out['table_removed'])
        self.assertEqual(fw.scripts, [])                       # the table was never touched
        self.assertTrue((Path(d) / 'a.service').exists())
        self.assertNotIn(['systemctl', 'daemon-reload'], calls)  # and nothing after the failure ran

    def test_a_failed_unlink_stops_before_the_reload_and_the_table(self):
        fw = self.fake(rows=[('fwd_in', 1, FL.GUARD)])
        d = _tmpdir()
        (Path(d) / 'a.service').write_text('x')
        (Path(d) / 'b-dir.service').mkdir()                    # unlink of a directory fails
        calls = []
        with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
            out = FL.guard_uninstall_units(units=('a.service', 'b-dir.service'), unit_dir=d, runner=self.runner(calls))
        self.assertFalse(out['ok'])
        self.assertIn('b-dir.service', out['error'])
        self.assertEqual(out['units_removed'], ['a.service'])  # the partial change is reported...
        self.assertFalse(out['table_removed'])                 # ...and the table is untouched
        self.assertEqual(fw.scripts, [])
        self.assertNotIn(['systemctl', 'daemon-reload'], calls)

    def test_a_failed_reload_stops_before_the_table(self):
        fw = self.fake(rows=[('fwd_in', 1, FL.GUARD)])
        d = _tmpdir()
        (Path(d) / 'a.service').write_text('x')
        calls = []

        def run(argv):
            calls.append(list(argv))
            if argv[:2] == ['systemctl', 'daemon-reload']:
                return 1, ''
            if 'is-active' in argv:
                return 3, 'inactive'
            if 'is-enabled' in argv:
                return 1, 'disabled'
            return 0, ''

        with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
            out = FL.guard_uninstall_units(units=('a.service',), unit_dir=d, runner=run)
        self.assertFalse(out['ok'])
        self.assertIn('daemon-reload', out['error'])
        self.assertFalse(out['table_removed'])
        self.assertEqual(fw.scripts, [])

    def test_a_table_that_is_absent_only_from_a_successful_listing_is_not_an_error(self):
        fw = self.fake(rules_raise='nft: No such file or directory', names=[])   # rules() fails; the listing has no table
        d = _tmpdir()
        (Path(d) / 'a.service').write_text('x')
        calls = []
        with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
            out = FL.guard_uninstall_units(units=('a.service',), unit_dir=d, runner=self.runner(calls))
        self.assertTrue(out['ok'], out)
        self.assertFalse(out['table'])                         # there was no table...
        self.assertFalse(out['table_removed'])                 # ...so nothing was dropped
        self.assertFalse((Path(d) / 'a.service').exists())

    def test_an_unreadable_listing_is_an_inspection_failure_and_changes_nothing(self):
        fw = self.fake(rules_raise='nft: No such file or directory', listing_raise='nft: cannot run')
        d = _tmpdir()
        (Path(d) / 'a.service').write_text('x')
        calls = []
        with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
            out = FL.guard_uninstall_units(units=('a.service',), unit_dir=d, runner=self.runner(calls))
        self.assertFalse(out['ok'])
        self.assertIn('cannot be inspected', out['error'])      # a failed listing is never 'absent'
        self.assertEqual(calls, [])                            # no systemctl ran at all
        self.assertTrue((Path(d) / 'a.service').exists())

    def test_a_unit_state_that_cannot_be_read_fails_the_verification(self):
        fw = self.fake(rows=[('fwd_in', 1, FL.GUARD)])
        d = _tmpdir()
        (Path(d) / 'a.service').write_text('x')
        calls = []

        def run(argv):
            calls.append(list(argv))
            if 'is-active' in argv:
                return 1, 'Failed to connect to bus: No such file or directory'
            if 'is-enabled' in argv:
                return 1, 'disabled'
            return 0, ''

        with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
            out = FL.guard_uninstall_units(units=('a.service',), unit_dir=d, runner=run)
        self.assertFalse(out['ok'])                            # fail closed: a read failure is not 'inactive'
        self.assertTrue(any('could not be read' in e for e in out['errors']), out)
        self.assertFalse((Path(d) / 'a.service').exists())     # the teardown itself ran; the verdict is the failure

    def test_an_unrecognized_or_blank_unit_state_is_not_success(self):
        """root's tenth read: rc 3 / rc 1 are only the affirmative missing states when the output says so"""
        cases = [
            ('is-active', 3, ''), ('is-active', 3, 'unknown'), ('is-active', 3, 'failed'),
            ('is-enabled', 1, ''), ('is-enabled', 0, ''), ('is-enabled', 0, 'masked'),
        ]
        for probe, rc, text in cases:
            fw = self.fake(rows=[], names=[FL.TABLE])   # no live rule: the unit-state check is the deciding one
            d = _tmpdir()
            (Path(d) / 'a.service').write_text('x')

            def run(argv, probe=probe, rc=rc, text=text):
                if probe in argv:
                    return rc, text
                if 'is-active' in argv:
                    return 3, 'inactive'
                if 'is-enabled' in argv:
                    return 1, 'disabled'
                return 0, ''

            with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
                out = FL.guard_uninstall_units(units=('a.service',), unit_dir=d, runner=run)
            self.assertFalse(out['ok'], (probe, rc, text, out))
            self.assertTrue(out['errors'], (probe, rc, text, out))

    def test_disabled_or_not_found_must_pair_with_its_rc(self):
        """root's eleventh read: 'disabled' with an unexpected rc must not pass; MEASURED on systemd 255.4, a unit
        unlinked and reloaded is unknown to the manager: is-enabled rc 4 'not-found' and is-active rc 4 'inactive'"""
        cases = [
            ('is-enabled', 2, 'disabled', False),
            ('is-enabled', 4, 'disabled', False),
            ('is-enabled', 1, 'not-found', False),
            ('is-enabled', 0, 'disabled', True),
            ('is-enabled', 1, 'disabled', True),
            ('is-enabled', 4, 'not-found', True),
            ('is-active', 3, 'inactive', True),
            ('is-active', 4, 'inactive', True),
            ('is-active', 4, 'unknown', False),
            ('is-active', 3, 'failed', False),
        ]
        for probe, rc, text, expect_ok in cases:
            fw = self.fake(rows=[], names=[FL.TABLE])   # no live rule: the unit-state pair is the deciding check
            d = _tmpdir()
            (Path(d) / 'a.service').write_text('x')

            def run(argv, probe=probe, rc=rc, text=text):
                if probe in argv:
                    return rc, text
                if 'is-active' in argv:
                    return 4, 'inactive'
                if 'is-enabled' in argv:
                    return 4, 'not-found'
                return 0, ''

            with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
                out = FL.guard_uninstall_units(units=('a.service',), unit_dir=d, runner=run)
            self.assertEqual(bool(out['ok']), expect_ok, (probe, rc, text, out))
            if not expect_ok:
                self.assertTrue(out['errors'], (probe, rc, text, out))

    def test_an_empty_or_malformed_nft_listing_is_an_inspection_failure(self):
        """root's tenth read: empty stdout or a missing nftables array is unreadable, never 'no table'"""
        for text in ('', '{}', 'not json', '{"nftables": "x"}'):
            fw = FL.Firewall(nft='/nonexistent/nft', lock=os.path.join(_tmpdir(), 'lock'))
            with mock.patch.object(fw, 'run', lambda args, text=text: text):
                with self.assertRaises(FL.Refused):
                    fw.table_names()
                with self.assertRaises(FL.Refused):
                    fw.rules()
                with self.assertRaises(FL.Refused):
                    fw.table_inspectable_or_absent()

    def test_an_empty_nftables_array_is_a_successful_listing(self):
        fw = FL.Firewall(nft='/nonexistent/nft', lock=os.path.join(_tmpdir(), 'lock'))
        with mock.patch.object(fw, 'run', lambda args: '{"nftables": []}'):
            self.assertEqual(fw.table_names(), [])
            self.assertEqual(fw.table_inspectable_or_absent(), ([], True))   # the table listing itself succeeded
        absent = FL.Firewall(nft='/nonexistent/nft', lock=os.path.join(_tmpdir(), 'lock'))
        with mock.patch.object(absent, 'run', lambda args: '{"nftables": []}'):
            with mock.patch.object(absent, 'rules', side_effect=FL.Refused('forward-firewall', 'no such table')):
                self.assertEqual(absent.table_inspectable_or_absent(), ([], False))

    def test_a_table_still_present_after_the_drop_fails_the_verification(self):
        fw = self.fake(rows=[('fwd_in', 1, FL.GUARD)], drop_works=False)
        d = _tmpdir()
        (Path(d) / 'a.service').write_text('x')
        calls = []
        with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
            out = FL.guard_uninstall_units(units=('a.service',), unit_dir=d, runner=self.runner(calls))
        self.assertFalse(out['ok'])                            # the delete returned 0, but the table is still there
        self.assertTrue(any('still present' in e for e in out['errors']), out)
        self.assertTrue(out['table_removed'])                  # the delete call itself succeeded; the read-back is the proof

    def test_a_clean_teardown_is_ok_only_after_the_table_reads_back_absent(self):
        fw = self.fake(rows=[('fwd_in', 1, FL.GUARD)])
        d = _tmpdir()
        (Path(d) / 'a.service').write_text('x')
        calls = []
        with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
            out = FL.guard_uninstall_units(units=('a.service',), unit_dir=d, runner=self.runner(calls))
        self.assertTrue(out['ok'], out)
        self.assertTrue(out['table_removed'])
        self.assertEqual(fw.scripts, [['delete', 'table', 'ip', FL.TABLE]])
        self.assertFalse((Path(d) / 'a.service').exists())

    def test_guard_inspect_removes_an_ipv6_only_table(self) -> None:
        firewall = self.fake(rows=[], rules_raise='IPv4 table absent', names=[])
        with mock.patch.object(FL, 'Firewall', return_value=firewall), \
                mock.patch.object(firewall, 'ipv6_table_present', return_value=True):
            result = FL.guard_inspect(remove=True)
        self.assertTrue(result['removed'])
        self.assertEqual(firewall.scripts, [['delete', 'table', 'ip6', FL.TABLE]])

    def test_guard_inspect_reads_absence_from_the_listing_too(self):
        fw = self.fake(rules_raise='nft: No such file or directory', names=[])
        with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
            out = FL.guard_inspect(remove=True)
        self.assertEqual(out, {'table': False, 'fwd_rules': 0, 'removed': False})
        self.assertEqual(fw.scripts, [])
        bad = self.fake(rules_raise='nft: Operation not permitted', names=[FL.TABLE])
        with mock.patch.object(FL, 'Firewall', lambda *a, **k: bad):
            out = FL.guard_inspect(remove=True)
        self.assertIn('Operation not permitted', out['error'])
        self.assertFalse(out['removed'])

    def test_a_live_forward_still_refuses_before_any_step(self):
        fw = self.fake(rows=[('fwd_in', 1, FL.GUARD), ('fwd_nat', 2, 'fwd:1001:127.150.1.1:8081:40000:1:2')])
        calls = []
        with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
            out = FL.guard_uninstall_units(units=('a.service',), unit_dir=_tmpdir(), runner=self.runner(calls))
        self.assertFalse(out['ok'])
        self.assertEqual(out['fwd_rules'], 1)
        self.assertEqual(calls, [])
        self.assertEqual(fw.scripts, [])


if __name__ == '__main__':
    unittest.main()
