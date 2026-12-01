"""lab 5 r24 (review 16): the three small findings the fifth read named.

- the event-driven guard: `guard_check()` (what doctor reads) and the update/rollback reconciliation of the units that
  live outside the kit directories (a rollback to a pre-guard kit must not leave an enabled timer behind);
- `frostline doctor`'s new guard row (missing rules -> fail with the one-line fix; unreadable -> warn, never a guess);
- the installer's uninstall of exactly those units, and the units' ConditionPathExists on the helper.
The watcher's own latency is measured in `fwd_guard_ns.py` S8 (real nft, real netlink, in a namespace)."""
import json
import os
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
from argparse import Namespace
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, '..')
KIT = os.path.join(HERE, '..', '..', 'kit')
sys.path.insert(0, TOOLS)
import frostline_forward_lease as FL  # noqa: E402
import frostline_hostcheck as HC  # noqa: E402


class GuardCheck(unittest.TestCase):
    def test_guard_check_reads_the_rules_without_writing(self):
        class Fake(FL.Firewall):
            def __init__(self, rows):
                super().__init__(nft='/nonexistent/nft', lock=os.path.join(_tmpdir(), 'lock'))
                self.rows = rows

            def rules(self):
                return self.rows

        with mock.patch.object(FL, 'Firewall', lambda *a, **k: Fake([('fwd_in', 1, FL.GUARD), ('fwd_in', 2, FL.GUARD), ('fwd_in', 3, FL.GUARD)])):
            self.assertEqual(FL.guard_check(), {'table': True, 'rules': 3, 'ok': True, 'expected': 3})
        with mock.patch.object(FL, 'Firewall', lambda *a, **k: Fake([('fwd_in', 1, FL.GUARD)])):
            self.assertEqual(FL.guard_check(), {'table': True, 'rules': 1, 'ok': False, 'expected': 3})
        with mock.patch.object(FL, 'Firewall', lambda *a, **k: (_ for _ in ()).throw(FL.Refused('forward-firewall', 'no such table'))):
            out = FL.guard_check()
        self.assertFalse(out['table'])
        self.assertIn('no such table', out['error'])

    def test_mount_has_the_check_and_monitor_verbs(self):
        mount = Path(TOOLS, 'frostline_mount.py').read_text()
        self.assertIn("argv == ['forward-guard', '--check']", mount)
        self.assertIn("argv == ['guard-monitor']", mount)


class GuardInspect(unittest.TestCase):
    """review 16/17: the maintenance verbs an uninstall/rollback runs: under the activation lock, refuse to touch a live
    forward"""

    def fake(self, rows):
        class Fake(FL.Firewall):
            def __init__(self):
                super().__init__(nft='/nonexistent/nft', lock=os.path.join(_tmpdir(), 'lock'))
                self.rows, self.scripts = rows, []
                self.dropped = False

            def rules(self):
                if self.dropped:
                    raise FL.Refused('forward-firewall', 'nft: No such file or directory')
                return self.rows

            def ipv6_table_present(self) -> bool:
                return False

            def table_names(self):
                return [] if self.dropped else [FL.TABLE]

            def run(self, args, script=None):
                self.scripts.append(list(args))
                if args[:2] == ['delete', 'table']:
                    self.dropped = True
                return ''
        return Fake()

    def test_a_live_forward_is_reported_and_never_touched(self):
        fw = self.fake([('fwd_in', 1, FL.GUARD), ('fwd_in', 2, FL.GUARD), ('fwd_in', 3, FL.GUARD),
                        ('fwd_nat', 4, 'fwd:1001:127.150.1.1:8081:40000:1:2')])
        with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
            out = FL.guard_inspect(remove=True)
        self.assertEqual((out['table'], out['fwd_rules'], out['removed']), (True, 1, False))
        self.assertEqual(fw.scripts, [])                   # nothing was changed

    def test_an_idle_table_is_dropped_on_remove(self):
        fw = self.fake([('fwd_in', 1, FL.GUARD), ('fwd_in', 2, FL.GUARD), ('fwd_in', 3, FL.GUARD)])
        with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
            out = FL.guard_inspect(remove=True)
            self.assertEqual((out['fwd_rules'], out['removed']), (0, True))
            self.assertEqual(fw.scripts, [['delete', 'table', 'ip', FL.TABLE]])
            out = FL.guard_inspect()                        # inspect alone never writes
            self.assertFalse(out['removed'])
            self.assertEqual(len(fw.scripts), 1)

    def test_uninstall_units_is_one_critical_section_and_refuses_a_live_forward(self):
        fw = self.fake([('fwd_in', 1, FL.GUARD), ('fwd_nat', 4, 'fwd:1001:127.150.1.1:8081:40000:1:2')])
        calls = []
        with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
            out = FL.guard_uninstall_units(units=('u.service',), unit_dir=_tmpdir(), runner=lambda argv: calls.append(argv) or 0)
        self.assertFalse(out['ok'])
        self.assertEqual(out['fwd_rules'], 1)
        self.assertEqual(calls, [])                       # refused before anything was stopped or removed

    def test_uninstall_units_stops_removes_drops_and_verifies(self):
        rows = [('fwd_in', 1, FL.GUARD), ('fwd_in', 2, FL.GUARD), ('fwd_in', 3, FL.GUARD)]
        fw = self.fake(rows)
        d = _tmpdir()
        for n in ('frostline-forward-guard-monitor.service', 'frostline-forward-guard.timer'):
            (Path(d) / n).write_text('[Unit]\n')
        calls = []

        def runner(argv):
            calls.append(argv)
            if 'is-active' in argv:
                return 3, 'inactive'
            if 'is-enabled' in argv:
                return 1, 'disabled'
            return 0, ''

        with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
            out = FL.guard_uninstall_units(units=('frostline-forward-guard-monitor.service', 'frostline-forward-guard.timer'),
                                           unit_dir=d, runner=runner)
        self.assertTrue(out['ok'], out)
        self.assertTrue(out['table_removed'])
        self.assertEqual(calls[0], ['systemctl', 'disable', '--now', 'frostline-forward-guard-monitor.service'])   # monitor first
        self.assertIn(['systemctl', 'daemon-reload'], calls)
        self.assertIn(['delete', 'table', 'ip', FL.TABLE], fw.scripts)
        self.assertFalse((Path(d) / 'frostline-forward-guard.timer').exists())
        self.assertEqual(out['units_removed'], ['frostline-forward-guard-monitor.service', 'frostline-forward-guard.timer'])

    def test_uninstall_units_stops_at_a_failed_stop_and_removes_nothing(self):
        """review 18: a failed stop/disable is a hard stop - the unit file is not removed and the table is not dropped"""
        fw = self.fake([('fwd_in', 1, FL.GUARD)])
        d = _tmpdir()
        (Path(d) / 'a.service').write_text('x')
        calls = []

        def runner(argv):
            calls.append(argv)
            if 'disable' in argv and argv[-1] == 'a.service':
                return 1, ''
            if 'is-active' in argv:
                return 0, 'active'
            if 'is-enabled' in argv:
                return 0, 'enabled'
            return 0, ''

        with mock.patch.object(FL, 'Firewall', lambda *a, **k: fw):
            out = FL.guard_uninstall_units(units=('a.service',), unit_dir=d, runner=runner)
        self.assertFalse(out['ok'])
        self.assertTrue(out['errors'])
        self.assertIn('a.service', out['error'])                # the unit still active is named...
        self.assertIn('active', out['error'])
        self.assertEqual(out['units_removed'], [])              # ...and nothing was removed, nothing dropped
        self.assertFalse(out['table_removed'])
        self.assertEqual(fw.scripts, [])
        self.assertTrue((Path(d) / 'a.service').exists())

    def test_an_unreadable_table_is_an_error_not_an_ok(self):
        class Bad(FL.Firewall):
            def __init__(self):
                super().__init__(nft='/nonexistent/nft', lock=os.path.join(_tmpdir(), 'lock'))

            def rules(self):
                raise FL.Refused('forward-firewall', 'nft: Operation not permitted')
        with mock.patch.object(FL, 'Firewall', lambda *a, **k: Bad()):
            out = FL.guard_inspect(remove=True)
        self.assertIn('Operation not permitted', out.get('error', ''))
        self.assertFalse(out['removed'])


class DoctorGuard(unittest.TestCase):
    def cfg(self, verb=True):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stack = Path(tmp.name) / 'stack'
        (stack / 'tools').mkdir(parents=True)
        (stack / 'tools' / 'frostline_mount.py').write_text(
            'if argv == [%r]: pass\n' % 'forward-guard' if verb else '# no guard\n')
        return Namespace(installed=True, stack=stack, state=Path(tmp.name) / 'state')

    def test_a_missing_guard_is_a_fail_with_the_one_line_fix(self):
        cfg = self.cfg()
        with mock.patch.object(HC, '_unit_active', lambda n: 'active'), \
             mock.patch.object(HC.subprocess, 'run', lambda *a, **k: Namespace(stdout=json.dumps({'table': False, 'rules': 0, 'ok': False, 'expected': 3}))):
            row = HC.guard_check(cfg)
        self.assertEqual(row['status'], 'fail')
        self.assertIn('restart frostline-forward-guard.service', row['fix'])
        self.assertIn('no table', row['saw'])

    def test_an_active_guard_is_ok_and_an_inactive_unit_is_a_warn(self):
        cfg = self.cfg()
        payload = json.dumps({'table': True, 'rules': 3, 'ok': True, 'expected': 3})
        with mock.patch.object(HC, '_unit_active', lambda n: 'active'), \
             mock.patch.object(HC.subprocess, 'run', lambda *a, **k: Namespace(stdout=payload)):
            self.assertEqual(HC.guard_check(cfg)['status'], 'ok')
        with mock.patch.object(HC, '_unit_active', lambda n: 'inactive' if 'timer' in n else 'active'), \
             mock.patch.object(HC.subprocess, 'run', lambda *a, **k: Namespace(stdout=payload)):
            row = HC.guard_check(cfg)
        self.assertEqual(row['status'], 'warn')
        self.assertIn('timer', row['saw'])

    def test_a_refused_inspection_is_a_warn_not_a_guess(self):
        cfg = self.cfg()
        with mock.patch.object(HC, '_unit_active', lambda n: 'active'), \
             mock.patch.object(HC.subprocess, 'run', lambda *a, **k: Namespace(stdout='')):
            row = HC.guard_check(cfg)
        self.assertEqual(row['status'], 'warn')
        self.assertIn('cannot be inspected', row['saw'])

    def test_a_kit_without_the_guard_is_not_reported(self):
        self.assertIsNone(HC.guard_check(self.cfg(verb=False)))


if __name__ == '__main__':
    unittest.main()
