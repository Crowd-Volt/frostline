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
import ast
import contextlib
import io
import os
import re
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
import frostline_forward_lease as FL    # noqa: E402
import frostline_mount as MOUNT         # noqa: E402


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

    def test_the_installer_clears_the_sudo_identity_and_calls_the_new_script(self):
        sh = Path(KIT, 'install.sh').read_text()
        i = sh.index('if [ "$MODE" = uninstall ]')
        block = sh[i:i + 2600]
        self.assertIn('frostline_guard_uninstall.py', block)
        self.assertNotIn('forward-guard --uninstall-units', block)
        self.assertIn('/usr/bin/env -u SUDO_UID -u SUDO_USER -u SUDO_GID', block)
        self.assertIn('exit 1', block)

    def test_the_service_account_sudo_line_does_not_name_the_teardown_or_the_installer_script(self):
        sh = Path(KIT, 'install.sh').read_text()
        i = sh.index('svc_rule=')
        block = sh[i:i + 2600]
        self.assertIn('frostline_mount.py mount *', block)
        self.assertIn('frostline_mount.py forward-guard --check', block)
        self.assertNotIn('frostline_mount.py *', block)          # no wildcard over the helper's arguments
        self.assertNotIn('--uninstall-units', block)
        self.assertNotIn('frostline_guard_uninstall.py', block)  # no sudoers entry names the installer script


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


class SudoersVerbCoverage(unittest.TestCase):
    """review 21 (root's twelfth read): the sudoers coverage check PARSES the call sites; it does not recognise them by
    spelling.

    r27 read fix 3: what a TEXT count cannot catch, so nobody reads the count as a proof: a helper name assembled from
    pieces at runtime (`COM'PONENTS'`), one split by quotes in ways the count's own spelling misses, a command generated
    by another program, or an exec whose argv is built after decoding. Those need the resolver (an argv list the parser
    walks) or a human; the count closes the plain spellings only, and fails closed on anything it does not recognise.

    - Python callers: every argv list that NAMES the mount helper (the filename as a string literal anywhere in the
      expression, or a name bound to such an expression in the same or the module scope) must carry its verb as the
      element right after the helper, and the verb MUST be a string literal - one parser sees single- and double-quoted
      alike. The kit's two thin wrappers (frostline_setup.py's run_helper/mount_helper) take the verb as their first
      argument under the same rule; the base list inside a wrapper ends at the helper and is skipped, as is the
      wrapper-to-wrapper pass-through. An argv list that ends at the helper anywhere else, or a verb that is not a
      literal, is a problem.
    - Shell callers: one documented pattern, the `"${MNT_HELPER[@]}" VERB` form runner/run.sh's installed branch uses;
      its arguments are shell expressions, so the pattern is dynamic ('*').
    - The (verb, argument pattern) set the call sites need must EQUAL the set install.sh grants, in both directions: a
      call site without a grant fails; a grant with no call site fails; a '*' grant fails where no call site passes
      dynamic arguments (wider than its call sites); a literal grant no call site uses fails. A pattern is '*' when the
      call site passes no argument or any argument that is not a literal; otherwise it is the literal arguments joined
      by spaces - `forward-guard --check` is the one fixed-argument case on both sides. `forward-guard
      --inspect/--remove` is admin-only (the read's decision) and deliberately outside the kit grants, so it is named
      here and skipped."""

    CALL_SITES = {
        # (the module docstring of this file names the pattern rules)
        'runner/run.sh',                       # tmpfs and umount of the launch's private prefix (shell)
        'tools/frostline_tree.py',             # host-side view mount and unmount
        'tools/frostline_setup.py',            # the runtime image verbs, through run_helper/mount_helper
        'tools/frostline_hostcheck.py',        # forward-guard --check (the doctor's inspection)
        'tools/frostline_client_main.py',      # forward-run (the client's code since #1061; frostline_client.py is the entry file)
        'tools/frostline_core.py',                  # forward-run
        'tools/frostline_commands/up_effects.py',  # audited display hint
        'tools/frostline_views.py',            # umount
        'tools/frostline_net.py',              # net-lock (lane net-replay r2: a replaying device's loopback-only egress)
    }
    WRAPPERS = {'tools/frostline_setup.py': ('run_helper', 'mount_helper')}
    ADMIN_ONLY = {'tools/frostline_update.py'}                     # forward-guard --inspect/--remove: admin-only
    NOT_CALL_SITES = {                                             # the helper's name in a docstring, comment or classifier
        'tools/frostline_errors.py',
        'tools/frostline_forward_lease.py',
        'tools/frostline_guard_uninstall.py',
        'tools/frostline_mount.py',
        'tools/frostline_nsguard.py',
        'tools/frostline_netlock.py',                              # the verb's implementation (its usage text)
        'kit/install.sh',                                          # the grants' own source (read by _grants())
        'kit/make_kit412.py',
    }
    HELPER = 'frostline_mount.py'
    # the one shell form: the installed branch's helper array straight before the verb. root's twelfth-read tightening:
    # EVERY invocation of the array must carry a verb the test can read as a literal (letters and dashes); one that
    # cannot (a variable, a substitution, a quoted word) FAILS the test - it is never skipped.
    SHELL_CALL_RX = re.compile(r'"\$\{MNT_HELPER\[@\]\}"\s+(\S+)')
    # r27 read fix 3 (the re-read): the ONE definition line, pinned to its exact text. A command substitution hidden in
    # `MNT_HELPER=(...)` used to add its mentions to the "allowed" side and could call the helper with any verb unseen.
    MNT_DEF = 'MNT_HELPER=(sudo -n /usr/bin/python3 -B "$FROSTLINE_HOME/stack/tools/frostline_mount.py")'
    # r27 read fix 2: the ONE benign mention, pinned by file and exact value and exempted at most once - the storage
    # warning's display text in up_effects.py. Everything else naming the helper outside the parsed argv lists fails.
    DISPLAY_HINT = ('tools/frostline_commands/up_effects.py',
                    'this launch ran on the disk path: the launch prefix is not on its private tmpfs, so the resource view '
                    'was rebuilt on disk too. The kit mount helper refused (sudo -n %s/tools/frostline_mount.py; '
                    '/etc/frostline/state must be a file naming the state root, as install.sh writes it), or '
                    'FROSTLINE_PREFIX_TMPFS=off.')
    # expressions that are not followed into when looking for the helper name: a stored command list, a plan dict or a
    # comprehension mentions the helper as DATA (line: launch.py's NSGUARD and the worker's env plan), not as a call
    CONTAINERS = (ast.Dict, ast.List, ast.Set, ast.Tuple, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


    # ---- the installer's side ----------------------------------------------------------------------------------------
    def _grants(self):
        """the (verb, argument pattern) grants install.sh writes for the mount helper: the service line's
        comma-separated entries and the forward line. Other helpers' grants on the line are ignored."""
        sh = Path(KIT, 'install.sh').read_text()
        svc = re.search(r'^[ \t]*svc_rule="([^"]+)"', sh, re.M).group(1)
        fwd = re.search(r'^[ \t]*forward_rule="([^"]+)"', sh, re.M).group(1)
        out = []
        for entry in [e.strip() for e in svc.split(',')] + [fwd.strip()]:
            toks = entry.split()
            at = [i for i, t in enumerate(toks) if t.endswith(self.HELPER)]
            if not at:
                continue                       # killrun / nsguard / stallsnap / sigtrace are other helpers
            i = at[0]
            if i + 1 >= len(toks):
                raise AssertionError('the installer entry names no verb: %r' % entry)
            out.append((toks[i + 1], ' '.join(toks[i + 2:])))
        return out

    # ---- the call sites' side ----------------------------------------------------------------------------------------
    @classmethod
    def _scope_map(cls, tree):
        """node id -> the nearest enclosing function (or the module), so name bindings do not leak between scopes."""
        scope = {}

        def walk(node, cur):
            scope[id(node)] = cur
            nxt = node if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else cur
            for child in ast.iter_child_nodes(node):
                walk(child, nxt)

        walk(tree, tree)
        return scope

    @classmethod
    def _bindings_by_scope(cls, tree, scopes):
        """{scope: {name: [assignment values]}}: every simple assignment is recorded in its own scope only."""
        out = {}
        for node in ast.walk(tree):
            targets, value = [], None
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets, value = [node.target], node.value
            for t in targets:
                if isinstance(t, ast.Name):
                    out.setdefault(id(scopes[id(node)]), {}).setdefault(t.id, []).append(value)
        return out

    @classmethod
    def _walk_expressing(cls, node):
        """yield the expression's nodes, not descending into containers (a stored argv list or a plan dict mentions the
        helper as data, not as a call)."""
        yield node
        if isinstance(node, cls.CONTAINERS):
            return
        for child in ast.iter_child_nodes(node):
            yield from cls._walk_expressing(child)

    @classmethod
    def _names_helper(cls, node, bindings, depth=0):
        """does this expression name the mount helper: the filename as a string literal anywhere in the expression, or a
        name assigned such an expression (a few levels deep, enough for the kit's variables)?"""
        for sub in cls._walk_expressing(node):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and cls.HELPER in sub.value:
                return True
            if isinstance(sub, ast.Name) and depth < 4:
                for value in bindings.get(sub.id, []):
                    if value is not None and cls._names_helper(value, bindings, depth + 1):
                        return True
        return False

    @staticmethod
    def _args_pattern(args):
        """the argument pattern a call site passes: '*' when it passes no argument or any argument that is not a string
        literal (a name, a call, a starred expression); else the literal arguments joined by spaces."""
        if not args:
            return '*'
        out = []
        for a in args:
            if isinstance(a, ast.Constant) and isinstance(a.value, str):
                out.append(a.value)
            else:
                return '*'
        return ' '.join(out)

    def _resolved_helper_ids(self, tree):
        """the ids of expressions the argv-list parser resolves as naming the helper (the matched element plus the
        name-bound expression behind a Name), so a string constant can be checked to sit under one. Works on the SAME
        tree the caller walks: ids are only meaningful within one parse."""
        scopes = self._scope_map(tree)
        by_scope = self._bindings_by_scope(tree, scopes)
        module_bindings = by_scope.get(id(tree), {})
        ids, seen = set(), set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.List):
                continue
            bindings = dict(module_bindings, **by_scope.get(id(scopes[id(node)]), {}))
            for elt in node.elts:
                if not self._names_helper(elt, bindings):
                    continue

                def mark(n, depth=0):
                    # follow the whole element subtree (a str(mount) call around the helper path) and every Name's
                    # bound values, so an expression-built helper path needs no exemption
                    if id(n) in seen or depth > 6:
                        return
                    seen.add(id(n))
                    ids.add(id(n))
                    for sub in self._walk_expressing(n):
                        if isinstance(sub, ast.Name):
                            for v in bindings.get(sub.id, []):
                                if v is not None:
                                    mark(v, depth + 1)

                mark(elt)
        return ids

    def _unconsumed_mentions(self, rel, src):
        """r27 read fix (fail closed on count): every string constant naming the helper that no parsed argv list
        resolves under - a tuple argv, a stored command string, a path reached by attribute or import - is a mention
        the checker does not understand, and it must be a problem, not silence. ONE benign shape is exempt: the storage
        warning's display text, pinned by file AND exact value and exempted at most once (DISPLAY_HINT). Everything else
        fails until it is looked at - a command string with a different verb, or a second copy, included."""
        tree = ast.parse(src)
        parents = {}
        for p in ast.walk(tree):
            for ch in ast.iter_child_nodes(p):
                parents[id(ch)] = p
        docstrings = set()
        for n in ast.walk(tree):
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.body:
                b = n.body[0]
                if isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant) and isinstance(b.value.value, str):
                    docstrings.add(id(b.value))
        resolved = self._resolved_helper_ids(tree)
        pinned, out = [0], []
        for c in ast.walk(tree):
            if not (isinstance(c, ast.Constant) and isinstance(c.value, str) and self.HELPER in c.value
                    and id(c) not in docstrings):
                continue
            if rel == self.DISPLAY_HINT[0] and c.value == self.DISPLAY_HINT[1]:
                # r27 read fix 2: pinned to ONE exact constant (the storage warning's display text) and exempted at
                # most once; a command string of the same shape, or a second copy, fails.
                if pinned[0]:
                    out.append('line %d: a second constant equal to the pinned display hint (a command written as a string?)'
                               % c.lineno)
                pinned[0] += 1
                continue
            n = c
            while n is not None and id(n) not in resolved:
                n = parents.get(id(n))
            if n is None:
                out.append('line %d: a string naming %s is not part of any argv list the checker parsed'
                           % (c.lineno, self.HELPER))
        return out

    def _python_call_sites(self, src, wrappers=()):
        """([(verb, pattern)], [problems]) parsed from one Python source. Every argv list that names the helper must
        carry its verb next; the verb must be a string literal. A list that ends at the helper is a wrapper's base
        (skipped), anywhere else it is a missing verb. Wrapper calls (run_helper/mount_helper) carry the verb as their
        first argument under the same literal rule; the wrapper-to-wrapper pass-through is skipped with their bodies."""
        tree = ast.parse(src)
        scopes = self._scope_map(tree)
        by_scope = self._bindings_by_scope(tree, scopes)
        module_bindings = by_scope.get(id(tree), {})
        out, problems = [], []
        wrapper_nodes = {id(n) for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name in wrappers
                         for n in ast.walk(f)}
        for node in ast.walk(tree):
            if isinstance(node, ast.List):
                bindings = dict(module_bindings, **by_scope.get(id(scopes[id(node)]), {}))
                for i, elt in enumerate(node.elts):
                    if not self._names_helper(elt, bindings):
                        continue
                    if i + 1 >= len(node.elts):
                        if id(node) not in wrapper_nodes:
                            problems.append('line %d: the helper is the last element of an argv list (the verb is missing)'
                                            % node.lineno)
                        continue
                    verb = node.elts[i + 1]
                    if not (isinstance(verb, ast.Constant) and isinstance(verb.value, str)):
                        problems.append('line %d: the verb after the helper is not a string literal' % verb.lineno)
                        continue
                    out.append((verb.value, self._args_pattern(node.elts[i + 2:])))
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in wrappers:
                if id(node) in wrapper_nodes:
                    continue                   # run_helper -> mount_helper(*args): the verbs are at the call sites
                if not node.args:
                    problems.append('line %d: %s() was called without a verb' % (node.lineno, node.func.id))
                    continue
                verb = node.args[0]
                if not (isinstance(verb, ast.Constant) and isinstance(verb.value, str)):
                    problems.append('line %d: the verb passed to %s() is not a string literal' % (verb.lineno, node.func.id))
                    continue
                out.append((verb.value, self._args_pattern(node.args[1:])))
        return out, problems

    @classmethod
    def _shell_call_sites(cls, text):
        """([verbs], [problems]) for a shell caller: every `${MNT_HELPER[@]}` invocation's next token must be a plain
        verb (letters and dashes, quoted or not). Anything else - a variable, a command substitution, a word the test
        cannot read - is a problem: an unresolved verb is never silently skipped."""
        verbs, problems = [], []
        for m in cls.SHELL_CALL_RX.finditer(text):
            token = m.group(1).strip('"\'')
            if re.fullmatch(r'[a-z][a-z-]*', token):
                verbs.append(token)
            else:
                problems.append('an invocation of ${MNT_HELPER[@]} has a verb the test cannot read as a literal: %r'
                                % m.group(1)[:40])
        return verbs, problems

    def _coverage_problems(self, grants, sources):
        """the checker the tests exercise: the call sites' (verb, pattern) needs and the installer's grants must match
        in both directions (see the class docstring)."""
        problems, needs = [], {}
        for rel, text in sources.items():
            if rel.endswith('.sh'):
                # r27 read fix 2: count EVERY mention, every spelling - the variable name anywhere and the helper's
                # file name anywhere. Allowed: the one definition (the MNT_HELPER=(...) line, which names both) plus
                # the parsed quoted invocations. A literal path call, $MNT_HELPER, ${MNT_HELPER}, ${MNT_HELPER[@]:0}
                # or ${MNT_HELPER[*]} then exceeds the count and fails.
                total = len(re.findall(r'MNT_HELPER', text)) + len(re.findall(r'frostline_mount\.py', text))
                d = re.search(r'MNT_HELPER=\([^)]*\)', text)
                allowed = len(self.SHELL_CALL_RX.findall(text))
                if not d or d.group(0).strip() != self.MNT_DEF:
                    problems.append('%s: the MNT_HELPER=(...) definition is not the expected line (%r) - a substitution '
                                    'or a call hidden in the definition would pass the count unseen'
                                    % (rel, (d.group(0).strip()[:120] + '...') if d else 'missing'))
                else:
                    allowed += len(re.findall(r'MNT_HELPER', d.group(0))) + len(re.findall(r'frostline_mount\.py', d.group(0)))
                if total != allowed:
                    problems.append('%s: %d helper mentions (every MNT_HELPER and frostline_mount.py spelling), only %d '
                                    'in the one definition plus the parsed \"${MNT_HELPER[@]}\" invocations - a literal call,'
                                    ' $MNT_HELPER, ${MNT_HELPER} or a :0 slice would pass silently'
                                    % (rel, total, allowed))
                verbs, bad = self._shell_call_sites(text)
                problems.extend('%s: %s' % (rel, p) for p in bad)
                for verb in verbs:
                    needs.setdefault(verb, set()).add('*')
                continue
            problems.extend('%s: %s' % (rel, p) for p in self._unconsumed_mentions(rel, text))
            calls, bad = self._python_call_sites(text, self.WRAPPERS.get(rel, ()))
            problems.extend('%s: %s' % (rel, p) for p in bad)
            for verb, pattern in calls:
                needs.setdefault(verb, set()).add(pattern)
        granted = {}
        for verb, pattern in grants:
            granted.setdefault(verb, set()).add(pattern)
        for verb, pats in sorted(needs.items()):
            got = granted.get(verb)
            if not got:
                problems.append('%s: a call site needs this verb and the installer grants no entry for it' % verb)
                continue
            dynamic = '*' in pats
            for p in sorted(pats):
                if p in got or (p != '*' and dynamic and '*' in got):
                    continue
                problems.append('%s: the call-site pattern %r is not covered by the grants %s' % (verb, p, sorted(got)))
        for verb, pats in sorted(granted.items()):
            if verb not in needs:
                problems.append('%s: the grant has no call site' % verb)
                continue
            dynamic = '*' in needs[verb]
            for p in sorted(pats):
                if p == '*' and not dynamic:
                    problems.append("%s: the '*' grant is wider than its call sites (none passes dynamic arguments)" % verb)
                elif p != '*' and p not in needs[verb]:
                    problems.append('%s: the grant pattern %r has no call site' % (verb, p))
        return problems

    def _sources(self):
        return {rel: Path(KIT).parent.joinpath(rel).read_text(errors='replace') for rel in self.CALL_SITES}

    def test_every_kit_file_that_calls_the_mount_helper_is_listed(self):
        # r27 read fix 3 (the re-read): every file under the tree - a shell file with no suffix included - is read; a
        # helper mention in a file that is not listed fails. (Suffix filtering used to let `stack/bin/*` pass unseen.)
        root = Path(KIT).resolve().parent
        seen = set()
        for p in root.rglob('*'):
            if not p.is_file() or 'tests' in p.parts or '__pycache__' in p.parts or p.suffix in ('.pyc', '.json'):
                continue
            try:
                if p.stat().st_size > 4 * 1024 * 1024:
                    continue                      # a large binary: nothing a shell call site can hide in
            except OSError:
                continue
            try:
                text = p.read_text(errors='replace')
            except OSError:
                continue
            if self.HELPER in text or 'MNT_HELPER' in text:
                seen.add(str(p.relative_to(root)))
        self.assertEqual(seen - set(self.CALL_SITES) - set(self.ADMIN_ONLY) - set(self.NOT_CALL_SITES), set(),
                         'a frostline_mount.py/MNT_HELPER mention is not covered by the sudoers verb test')

    def test_callers_match_the_source_and_every_grant_has_a_caller(self):
        """root's twelfth read: parsed call sites vs granted (verb, pattern) pairs, in both directions"""
        self.assertEqual(self._coverage_problems(self._grants(), self._sources()), [])

    def test_a_new_double_quoted_verb_in_an_existing_caller_is_caught(self):
        """root's twelfth read: the parser sees any string literal, so a double-quoted verb cannot slip past"""
        sources = self._sources()
        sources['tools/frostline_tree.py'] += ("\nFROSTLINE_VIEW_NUKE = json.dumps(['sudo', '-n', '/usr/bin/python3', '-B', "
                                        "str(FL_HOME / 'stack/tools/frostline_mount.py'), \"image-nuke\"])\n")
        problems = self._coverage_problems(self._grants(), sources)
        self.assertTrue(any('image-nuke' in p for p in problems), problems)

    def test_an_unliteral_verb_fails_the_check(self):
        """root's twelfth read: a verb that is not a literal cannot be checked against the grants, so it fails"""
        sources = self._sources()
        sources['tools/frostline_tree.py'] += ("\nVERB = 'mount'\nFROSTLINE_VIEW_X = json.dumps(['sudo', '-n', '/usr/bin/python3', "
                                        "'-B', str(FL_HOME / 'stack/tools/frostline_mount.py'), VERB])\n")
        problems = self._coverage_problems(self._grants(), sources)
        self.assertTrue(any('not a string literal' in p for p in problems), problems)

    def test_an_extra_wider_grant_beside_the_expected_one_is_caught(self):
        """root's twelfth read: a '*' grant beside forward-guard's --check is wider than its call sites"""
        grants = self._grants() + [('forward-guard', '*')]
        problems = self._coverage_problems(grants, self._sources())
        self.assertTrue(any('forward-guard' in p and 'wider' in p for p in problems), problems)

    def test_a_grant_with_no_caller_is_caught(self):
        grants = self._grants() + [('image-inspect', '*')]
        problems = self._coverage_problems(grants, self._sources())
        self.assertTrue(any('image-inspect' in p and 'no call site' in p for p in problems), problems)

    def test_removing_the_mount_grant_is_caught(self):
        """the read's medium finding: the narrowed line dropped the launcher's grants; a removed one must fail"""
        grants = [g for g in self._grants() if g != ('mount', '*')]
        problems = self._coverage_problems(grants, self._sources())
        self.assertTrue(any('mount' in p for p in problems), problems)

    def test_tmpfs_is_in_the_service_line(self):
        """the read's medium finding: the narrowed line dropped the launcher's tmpfs grant"""
        self.assertIn(('tmpfs', '*'), self._grants())


    def test_a_shell_verb_the_test_cannot_read_fails(self):
        """root's twelfth-read tightening: an invocation whose verb is not a literal is a failure, never skipped"""
        sources = self._sources()
        sources['runner/run.sh'] += '\n  do_x(){ "${MNT_HELPER[@]}" "$WHICH" x 2>/dev/null; }\n'
        problems = self._coverage_problems(self._grants(), sources)
        self.assertTrue(any('cannot read as a literal' in p for p in problems), problems)

    def test_an_unquoted_helper_array_mention_fails_the_count(self):
        """r27 read fix: an unquoted ${MNT_HELPER[@]} is a mention the documented form does not consume (never skipped)"""
        sources = self._sources()
        sources['runner/run.sh'] += '\n  do_y(){ ${MNT_HELPER[@]} mount x 2>/dev/null; }\n'
        problems = self._coverage_problems(self._grants(), sources)
        self.assertTrue(any('mentions' in p for p in problems), problems)

    def test_every_shell_spelling_is_counted(self):
        """r27 read fix 2: a literal path call, $MNT_HELPER, ${MNT_HELPER} and ${MNT_HELPER[@]:0} are all mentions"""
        probes = {
            'literal': '\n  do_1(){ sudo -n /usr/bin/python3 -B "$FROSTLINE_HOME/stack/tools/frostline_mount.py" image-nuke; }\n',
            'dollar': '\n  do_2(){ "$MNT_HELPER" image-nuke; }\n',
            'braced': '\n  do_3(){ ${MNT_HELPER} image-nuke; }\n',
            'slice': '\n  do_4(){ "${MNT_HELPER[@]:0} image-nuke"; }\n',
        }
        for name in sorted(probes):
            with self.subTest(name):
                sources = self._sources()
                sources['runner/run.sh'] += probes[name]
                problems = self._coverage_problems(self._grants(), sources)
                self.assertTrue(any('mentions' in p for p in problems), (name, problems))

    def test_a_substitution_in_the_definition_is_caught(self):
        """r27 read fix 3 (the re-read): mentions cannot hide inside MNT_HELPER=(...); the definition is pinned"""
        sources = self._sources()
        sources['runner/run.sh'] = sources['runner/run.sh'].replace(
            self.MNT_DEF,
            'MNT_HELPER=($(echo sudo -n /usr/bin/python3 -B "$FROSTLINE_HOME/stack/tools/frostline_mount.py" image-nuke))',
            1)
        problems = self._coverage_problems(self._grants(), sources)
        self.assertTrue(any('definition is not the expected' in p for p in problems), problems)

    def test_a_command_string_beside_the_display_hint_fails(self):
        """r27 read fix 2: the display hint is pinned to one exact constant; a command string of the same shape fails"""
        sources = self._sources()
        sources['tools/frostline_tree.py'] += "\nFROSTLINE_CMD = 'sudo -n %s/tools/frostline_mount.py image-nuke' % FL_HOME\n"
        problems = self._coverage_problems(self._grants(), sources)
        self.assertTrue(any('is not part of any argv list' in p for p in problems), problems)

    def test_a_second_hostcheck_constant_in_a_tuple_fails(self):
        """r27 read fix 2: only the resolved mount path is understood; a second constant in a tuple argv fails"""
        sources = self._sources()
        sources['tools/frostline_hostcheck.py'] += ("\nM2 = 'frostline_mount.py'\n"
                                                    "FROSTLINE_X = ('sudo', '-n', 'python3', M2, 'image-nuke')\n")
        problems = self._coverage_problems(self._grants(), sources)
        self.assertTrue(any('is not part of any argv list' in p for p in problems), problems)

    def test_a_tuple_argv_mention_fails_the_count(self):
        """r27 read fix: a tuple argv (any non-list position) naming the helper is not consumed by the parser"""
        sources = self._sources()
        sources['tools/frostline_tree.py'] += ("\nFROSTLINE_VIEW_T = ('sudo', '-n', '/usr/bin/python3', '-B', "
                                        "str(FL_HOME / 'stack/tools/frostline_mount.py'), 'mount')\n")
        problems = self._coverage_problems(self._grants(), sources)
        self.assertTrue(any('is not part of any argv list' in p for p in problems), problems)


class SudoersEmission(unittest.TestCase):
    """root's twelfth-read tightening: the coverage test also compares the EXACT grants the installer EMITS, per
    principal and per mode. The block that writes the sudoers file is extracted from kit/install.sh and RUN (TEAM=0 and
    TEAM=1, an admin named), and every NOPASSWD line must equal the expected set for that mode - so a grant moved
    between principals or widened fails, and a line that names the teardown (or the installer script) can never pass."""

    SVC_TAIL = ['/usr/bin/python3 -B $P/stack/tools/killrun.py *',
                '/usr/bin/python3 -B $P/stack/tools/frostline_mount.py mount *',
                '/usr/bin/python3 -B $P/stack/tools/frostline_mount.py umount *',
                '/usr/bin/python3 -B $P/stack/tools/frostline_mount.py tmpfs *',
                '/usr/bin/python3 -B $P/stack/tools/frostline_mount.py image-install *',
                '/usr/bin/python3 -B $P/stack/tools/frostline_mount.py image-mount *',
                '/usr/bin/python3 -B $P/stack/tools/frostline_mount.py image-umount *',
                '/usr/bin/python3 -B $P/stack/tools/frostline_mount.py image-remove *',
                '/usr/bin/python3 -B $P/stack/tools/frostline_mount.py forward-guard --check',
                '/usr/bin/python3 -B $P/stack/tools/frostline_mount.py net-lock *',
                '/usr/bin/python3 -B $P/stack/tools/frostline_nsguard.py *',
                '/usr/bin/python3 -B $P/stack/tools/stallsnap.py *',
                '/usr/bin/bash $P/stack/tools/sigtrace.sh *']
    FWD = '/usr/bin/python3 -I -B $P/stack/tools/frostline_mount.py forward-run *'
    # r27 read fix: EVERY non-comment, non-blank emitted line is compared, not only the NOPASSWD ones - a Defaults line
    # or a grant emitted without the NOPASSWD tag (invisible to a NOPASSWD-filtered comparison) fails now.
    DEFAULTS = ['Defaults>frostline env_keep += "FROSTLINE_OUTPUT FROSTLINE_CALLER NO_COLOR COLUMNS"',
                'Defaults>frostline env_keep += "FROSTLINE_UITEST_* FROSTLINE_UITARGET_* FROSTLINE_CHILD_ENV_*"',
                'Defaults>frostline env_keep += "FROSTLINE_DEVICE FROSTLINE_DEVICE_SLOTS FROSTLINE_EXEC_SLOTS"',
                'Defaults>frostline env_keep += "FROSTLINE_BOOTSTRAP_EVIDENCE_DIR"',
                'Defaults>frostline env_keep += "FROSTLINE_RESERVE_ON_8"',
                'Defaults>frostline env_keep += "FROSTLINE_SW_RASTER_WAIT"',
                # lab 3 v166 per-call settings (install.sh), on the Release B line since #1030
                'Defaults>frostline env_keep += "FROSTLINE_APP_DATA_PERIOD FROSTLINE_DYLD_CACHE FROSTLINE_XCT_DYLD_CACHE FROSTLINE_XCT_DERIVED"',
                'Defaults>frostline env_keep += "FROSTLINE_EXEC_TIMEOUT FROSTLINE_FRAMELOGS FROSTLINE_NO_PROGRESS FROSTLINE_READY_ALERT_S FROSTLINE_TREE_WAIT FROSTLINE_FLOW_AX_TREE"',
                'Defaults>frostline env_keep += "FROSTLINE_GLASS_NATIVE FROSTLINE_GLASS_GAUSS_ORIGINAL FROSTLINE_HOST_HOME FROSTLINE_INTERFACE_COORDS"',
                'Defaults>frostline env_keep += "FROSTLINE_IOHID_INJECTOR FROSTLINE_OCR_FETCH FROSTLINE_PREWARM_KBD FROSTLINE_PLAN_NATIVE FROSTLINE_TAP_SHADOW"',
                'Defaults>frostline env_keep += "FROSTLINE_MONITOR_MIN_PERIOD_S"',
                'Defaults>frostline env_keep += "FROSTLINE_CTRL_SOCKET"',
                'Defaults>frostline env_keep += "FROSTLINE_ADAPTIVE_RATE"',
                'Defaults>frostline env_keep += "FROSTLINE_STAGES"']

    def _block(self):
        sh = Path(KIT, 'install.sh').read_text()
        return sh.split('# SUDOERS_DRAFT_BEGIN', 1)[1].split('# SUDOERS_DRAFT_END', 1)[0]

    def emitted(self, team, admin='theadmin'):
        tmp = _tmpdir()
        # root ruling 9 / REVIEW-1430: the rules are rendered by KIT_SWITCH_PY once per checked kit directory (never the
        # PREFIX link); here one kit directory under a plain prefix, mapped back to $P for the expectations
        sh = Path(KIT, 'install.sh').read_text()
        found = re.search(r"^KIT_SWITCH_PY='\n(.*?)^'\n", sh, re.S | re.M)
        assert found, 'install.sh has no KIT_SWITCH_PY'
        helper = found.group(1)
        env = dict(os.environ, TEAM=str(team), ADMIN_RULE='1', ADMIN=admin, PREFIX='/opt/fltest', SVC_USER='frostline',
                   KITS='/opt/fltest-kits', KIT_ID='k1', OLD_ID='', SUDOERS_TMP=os.path.join(tmp, 'sudoers'),
                   KIT_SWITCH_PY=helper)
        prelude = 'kit_roots=(/opt/fltest-kits/k1)\n'
        p = subprocess.run(['bash', '-c', prelude + self._block()], env=env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return [l.replace('/opt/fltest', '$P') for l in Path(tmp, 'sudoers').read_text().splitlines()
                if l.strip() and not l.startswith('#')]

    KIT_ROOTS = ('$P-kits/k1',)   # the checked kit directories only: never the PREFIX link (REVIEW-1430 F2)

    def per_kit(self, rules: list[str]) -> str:
        return ', '.join(r.replace('$P/', root + '/') for root in self.KIT_ROOTS for r in rules)

    def expected(self, team, admin='theadmin'):
        lines = list(self.DEFAULTS)
        fwd = self.per_kit([self.FWD])
        lines.append('frostline ALL=(root) NOPASSWD: ' + self.per_kit(self.SVC_TAIL))
        if team == 0:
            lines.append('frostline ALL=(root) NOPASSWD: ' + fwd)
        lines.append('%s ALL=(frostline) NOPASSWD: %s' % (admin, self.per_kit(['$P/bin/frostline'])))
        lines.append('%s ALL=(root) NOPASSWD: %s' % (admin, fwd))
        if team == 1:
            lines.append('%frostline-users ALL=(frostline) NOPASSWD: ' + self.per_kit(['$P/bin/frostline']))
            lines.append('%frostline-users ALL=(root) NOPASSWD: ' + fwd)
        return lines

    def problems(self, team, got=None):
        got = self.emitted(team) if got is None else got
        want = self.expected(team)
        out = []
        for l in got:
            if 'ALL=(' in l and 'NOPASSWD:' not in l:
                out.append('an emitted grant line carries no NOPASSWD: %r' % l[:200])
            if l not in want:
                out.append('an emitted line is not in the expected set for this mode: %r' % l[:200])
        for l in want:
            if l not in got:
                out.append('a rule this mode must emit is missing or changed: %r' % l[:200])
        return out

    def test_single_user_mode_emits_exactly_these_grants(self):
        self.assertEqual(self.problems(0), [])
        self.assertNotIn('%frostline-users', ' '.join(self.emitted(0)))     # no member line on a solo box

    def test_team_mode_emits_exactly_these_grants(self):
        self.assertEqual(self.problems(1), [])
        self.assertIn('%frostline-users ALL=(root) NOPASSWD: ' + self.per_kit([self.FWD]), self.emitted(1))

    def test_a_grant_moved_between_principals_fails(self):
        got = self.emitted(0)
        moved = [l.replace('theadmin ALL=(root) NOPASSWD: ', 'frostline ALL=(root) NOPASSWD: ')
                 if l == 'theadmin ALL=(root) NOPASSWD: ' + self.per_kit([self.FWD]) else l for l in got]
        self.assertTrue(self.problems(0, got=moved), 'a grant moved to another principal must fail')

    def test_a_widened_grant_fails(self):
        got = [l.replace('forward-guard --check', 'forward-guard *') for l in self.emitted(0)]
        self.assertTrue(self.problems(0, got=got), 'a widened grant must fail')

    def test_no_line_names_the_teardown_or_the_installer_script(self):
        for team in (0, 1):
            joined = ' '.join(self.emitted(team))
            self.assertNotIn('--uninstall-units', joined)
            self.assertNotIn('frostline_guard_uninstall.py', joined)

    def test_every_grant_line_carries_nopasswd(self):
        """r27 read fix: a grant line without the NOPASSWD tag must fail (it was invisible to the NOPASSWD-only view)"""
        for team in (0, 1):
            for l in self.emitted(team):
                if 'ALL=(' in l:
                    self.assertIn('NOPASSWD:', l)
        got = [l.replace('NOPASSWD: ', '') if l.startswith('theadmin ALL=(frostline)') else l for l in self.emitted(0)]
        self.assertTrue(self.problems(0, got=got), 'a grant without NOPASSWD: must fail')


if __name__ == '__main__':
    unittest.main()
