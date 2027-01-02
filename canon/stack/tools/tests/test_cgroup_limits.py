"""Unit cgroup accounting at stop (CENSUS-fixed-limits rows 9 and 12): `frostline-limit-hit` lines for a cgroup OOM
kill or a refused task, kept in the run record (and in ExecStopPost `unit-cgroup.json` so OOM evidence survives
runner SIGKILL) and read by `run show`, `status` and `doctor`.
Run: python3 -m unittest canon/stack/tools/tests/test_cgroup_limits.py"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
STACK = HERE.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_cgroup as FC    # noqa: E402
import frostline_runs as FRU     # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

# SEC-2632 F1: a launch's controller is STATE/controller-runs/app-h85-I-<suffix> of the unit its session recorded
LAUNCH_UNIT = 'ios-linux-app-h85-I-20261210T120000Z-00a1b2'
LAUNCH_CTL = 'app-h85-I-20261210T120000Z-00a1b2'


def write_cgroup(base, **files):
    base.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (base / name.replace('__', '.')).write_text(text)
    return base


class Rows(unittest.TestCase):
    def test_an_oom_kill_is_a_unit_memory_hit(self):
        files = {'memory.events': 'low 0\nhigh 0\nmax 3\noom 0\noom_kill 2\n', 'memory.peak': '2147483648\n',
                 'memory.max': '4294967296\n'}
        rows = FC.rows({'files': files})
        self.assertEqual([r['name'] for r in rows], ['unit-memory'])
        self.assertEqual((rows[0]['action'], rows[0]['n'], rows[0]['value'], rows[0]['limit']),
                         ('killed', 2, 2147483648, 4294967296))
        self.assertEqual((rows[0]['lane'], rows[0]['proc'], rows[0]['real']), ('canon', 'unit', 'unbounded'))

    def test_a_refused_task_is_a_unit_pids_hit(self):
        quiet = {'pids.events': 'max 0\n', 'pids.peak': '1000', 'pids.max': '4096'}
        self.assertEqual(FC.rows({'files': quiet}), [])   # the events file is the verdict, not the peak
        rows = FC.rows({'files': dict(quiet, **{'pids.events': 'max 7\n', 'pids.peak': '5000'})})
        self.assertEqual([r['name'] for r in rows], ['unit-pids'])
        self.assertEqual((rows[0]['action'], rows[0]['n'], rows[0]['limit']), ('refused', 7, 4096))

    def test_three_quarters_is_a_high_water_mark_not_a_hit(self):
        near = {'memory.peak': '4000', 'memory.max': '4096', 'memory.events': 'oom_kill 0'}
        self.assertEqual([(r['name'], r['action']) for r in FC.rows({'files': near})], [('unit-memory', 'high-water')])
        below = {'memory.peak': '1000', 'memory.max': '4096', 'memory.events': 'oom_kill 0'}
        self.assertEqual(FC.rows({'files': below}), [])
        # no oom_kill line at all (a partial file) reads as zero kills, so the peak alone is a high-water mark
        self.assertEqual([r['action'] for r in
                          FC.rows({'files': {'memory.events': 'max 5', 'memory.peak': '4000', 'memory.max': '4096'}})],
                         ['high-water'])

    def test_absent_files_and_no_fixed_bound_are_silent(self):
        self.assertEqual(FC.rows(None), [])
        self.assertEqual(FC.rows({}), [])
        self.assertEqual(FC.rows({'files': {}}), [])
        # `max` in memory.max / pids.max means no bound: a peak is not a near-limit
        self.assertEqual(FC.rows({'files': {'memory.max': 'max\n', 'memory.peak': '9999999', 'pids.max': 'max\n', 'pids.peak': '9'}}), [])

    def test_read_dir_reads_only_what_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = write_cgroup(Path(tmp) / 'cg', memory__events='oom_kill 1\n', memory__peak='5\n',
                                pids__events='max 0\n', junk='x')
            files = FC.read_dir(base)
            self.assertEqual(sorted(files), ['memory.events', 'memory.peak', 'pids.events'])
            self.assertEqual(FC.read_dir(Path(tmp) / 'missing'), {})

    def test_lines_round_trip_through_the_shared_parser(self):
        files = {'memory.events': 'oom_kill 1', 'memory.peak': '100', 'memory.max': '200',
                 'pids.events': 'max 4', 'pids.peak': '900', 'pids.max': '1000'}
        rows = FC.rows({'files': files})
        parsed = [FRU.parse_limit_line(text.encode()) for text in FC.lines({'files': files})]
        self.assertTrue(all(parsed), FC.lines({'files': files}))
        self.assertEqual([{k: v for k, v in p.items()} for p in parsed],
                         [{k: v for k, v in r.items() if k != 'file'} for r in rows])
        entries = FRU.limits_hit(rows)   # the reader's own aggregation, hit first, most hits first
        self.assertEqual([(e['name'], e['hit'], e['count']) for e in entries],
                         [('unit-pids', True, 4), ('unit-memory', True, 1)])
        self.assertIn('unit-memory', FRU.limit_text(entries[1]))


class SelfReaderAndStopPost(unittest.TestCase):
    """P2/P3: --self enforces the same v2-line and unit-name guards, walks up from child cgroups,
    honors remapped cgroup2 mounts, omits raw paths/UIDs, and --stop-post survives runner SIGKILL."""
    UNIT_REL = '/user.slice/user-1000.slice/user@1000.service/app.slice/ios-linux-app-h85-I-1.service'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cg_root = self.root / 'sys-fs-cgroup'
        self.unit_dir = write_cgroup(
            self.cg_root / self.UNIT_REL.lstrip('/'),
            memory__events='oom_kill 2\n',
            memory__peak='2000\n',
            memory__max='2048\n',
        )

    def _proc(self, text):
        p = self.root / 'proc-cgroup'
        p.write_text(text)
        return p

    def test_self_reader_reads_unit_without_raw_path_or_uid(self):
        got = FC.read_self(proc_cgroup=self._proc('0::' + self.UNIT_REL + '\n'), cgroup_root=str(self.cg_root))
        self.assertIsNotNone(got)
        self.assertEqual(got['unit'], 'ios-linux-app-h85-I-1.service')
        self.assertNotIn('path', got)
        self.assertNotIn('user-1000', json.dumps(got))
        self.assertEqual(sorted(got['files']), ['memory.events', 'memory.max', 'memory.peak'])

    def test_self_reader_sanitizes_uid_template_suffix_in_unit_name(self):
        rel = '/user.slice/user-1000.slice/ios-linux-app-h85-I@1000.service'
        write_cgroup(self.cg_root / rel.lstrip('/'), memory__events='oom_kill 1\n')
        got = FC.read_self(proc_cgroup=self._proc('0::' + rel + '\n'), cgroup_root=str(self.cg_root))
        self.assertEqual(got['unit'], 'ios-linux-app-h85-I.service')
        self.assertNotIn('1000', json.dumps(got))

    def test_self_reader_enforces_v2_line_and_unit_name_guards(self):
        for rel in ('/user.slice/other.service', '/user.slice/foo-ios-linux-app-x.service',
                    '/user.slice/ios-linux-app-x/inner.scope', '/',
                    '/user.slice/../ios-linux-app-h85-I-1.service'):
            write_cgroup(self.cg_root / rel.strip('/').replace('..', 'dotdot'), memory__events='oom_kill 1\n')
            self.assertIsNone(FC.read_self(proc_cgroup=self._proc('0::%s\n' % rel), cgroup_root=str(self.cg_root)), rel)
        # v1-only file where the last line matches a real unit name: must still be ignored without 0::
        v1_only = self._proc('1:name=systemd:/user.slice\n12:memory:%s\n' % self.UNIT_REL)
        self.assertIsNone(FC.read_self(proc_cgroup=v1_only, cgroup_root=str(self.cg_root)))
        # mixed v1/v2 file where a trailing v1 line points at a different unit with different counters:
        # dropping the `0::` filter picks the wrong line and changes unit/counters
        wrong_rel = '/user.slice/user-1000.slice/user@1000.service/app.slice/ios-linux-app-v1-wrong.service'
        write_cgroup(self.cg_root / wrong_rel.lstrip('/'), memory__events='oom_kill 99\n')
        mixed = self._proc('0::%s\n12:memory:%s\n' % (self.UNIT_REL, wrong_rel))
        got = FC.read_self(proc_cgroup=mixed, cgroup_root=str(self.cg_root))
        self.assertIsNotNone(got)
        self.assertEqual(got['unit'], 'ios-linux-app-h85-I-1.service')
        self.assertEqual(FC.counters(got)['memory']['oom_kill'], 2)
        # unreadable / invalid UTF-8 /proc/self/cgroup -> None, never raises
        bad = self.root / 'bad-proc'
        bad.write_bytes(b'\xff\xfe')
        self.assertIsNone(FC.read_self(proc_cgroup=bad, cgroup_root=str(self.cg_root)))

    def test_self_reader_walks_up_from_child_cgroup_and_nested_lookalike_to_enclosing_unit(self):
        child_rel = self.UNIT_REL + '/sub/runner-child'
        write_cgroup(self.cg_root / child_rel.lstrip('/'), memory__events='oom_kill 0\n')
        got = FC.read_self(proc_cgroup=self._proc('0::' + child_rel + '\n'), cgroup_root=str(self.cg_root))
        self.assertIsNotNone(got)
        self.assertEqual(got['unit'], 'ios-linux-app-h85-I-1.service')
        self.assertNotIn('path', got)
        self.assertEqual(FC.counters(got)['memory']['oom_kill'], 2)
        # A nested lookalike child (`ios-linux-app-other.service`) must not shadow the enclosing launch unit
        nested_rel = self.UNIT_REL + '/sub/ios-linux-app-other.service'
        write_cgroup(self.cg_root / nested_rel.lstrip('/'), memory__events='oom_kill 77\n')
        got_nested = FC.read_self(proc_cgroup=self._proc('0::' + nested_rel + '\n'), cgroup_root=str(self.cg_root))
        self.assertIsNotNone(got_nested)
        self.assertEqual(got_nested['unit'], 'ios-linux-app-h85-I-1.service')
        self.assertEqual(FC.counters(got_nested)['memory']['oom_kill'], 2)

    def test_self_reader_mountinfo_skips_non_matching_and_empty_mounts_with_octal_unescaping(self):
        # First mount: cgroup2 subtree for another slice (must not hide the full hierarchy)
        # Second mount: full cgroup2 mount with no files for this unit (must keep trying)
        # Third mount: full cgroup2 mount with `\040` space in mount point holding the unit's counters
        other_sub = self.root / 'other sub'
        empty_cg = self.root / 'empty cg'
        full_cg = self.root / 'full cg'
        other_sub.mkdir()
        empty_cg.mkdir()
        write_cgroup(full_cg / self.UNIT_REL.lstrip('/'), memory__events='oom_kill 5\n', memory__max='4096\n')
        esc = lambda p: str(p).replace(' ', '\\040')
        mountinfo = self.root / 'mountinfo'
        mountinfo.write_text(
            '20 1 0:20 / /tmp rw - tmpfs tmpfs rw\n'
            '30 1 0:30 /user.slice/other.slice %s rw - cgroup2 none rw\n'
            '31 1 0:30 / %s rw - cgroup2 none rw\n'
            '32 1 0:30 / %s rw - cgroup2 none rw\n' % (esc(other_sub), esc(empty_cg), esc(full_cg))
        )
        got = FC.read_self(proc_cgroup=self._proc('0::' + self.UNIT_REL + '\n'), mountinfo_path=str(mountinfo))
        self.assertIsNotNone(got)
        self.assertEqual(FC.counters(got)['memory']['oom_kill'], 5)

        # Also a delegated subtree mount whose mount root covers the unit
        del_cg = self.root / 'delegated cg'
        write_cgroup(del_cg / 'user@1000.service/app.slice/ios-linux-app-h85-I-1.service', memory__events='oom_kill 6\n')
        mountinfo_sub = self.root / 'mountinfo-sub'
        mountinfo_sub.write_text(
            '40 1 0:30 /user.slice/user-1000.slice %s rw - cgroup2 none rw\n' % esc(del_cg)
        )
        got_sub = FC.read_self(proc_cgroup=self._proc('0::' + self.UNIT_REL + '\n'), mountinfo_path=str(mountinfo_sub))
        self.assertIsNotNone(got_sub)
        self.assertEqual(FC.counters(got_sub)['memory']['oom_kill'], 6)

    def test_stop_post_captures_oom_counters_and_omits_raw_path(self):
        ctl = self.root / 'ctl'
        ctl.mkdir()
        out = ctl / 'unit-cgroup.json'
        payload = FC.write_stop_post(
            out,
            env={'SERVICE_RESULT': 'oom-kill', 'EXIT_CODE': 'killed', 'EXIT_STATUS': 'KILL'},
            proc_cgroup=self._proc('0::' + self.UNIT_REL + '/child\n'),
            cgroup_root=str(self.cg_root),
        )
        saved = json.loads(out.read_text())
        self.assertEqual(saved, payload)
        self.assertEqual((saved['service_result'], saved['exit_code'], saved['exit_status']),
                         ('oom-kill', 'killed', 'KILL'))
        self.assertEqual(saved['cgroup']['unit'], 'ios-linux-app-h85-I-1.service')
        self.assertNotIn('path', saved['cgroup'])
        self.assertNotIn('user-1000', out.read_text())
        self.assertEqual(FC.counters(saved['cgroup'])['memory']['oom_kill'], 2)

    def test_stop_post_records_unit_killed_counters_unavailable(self):
        ctl = self.root / 'ctl-killed'
        ctl.mkdir()
        out = ctl / 'unit-cgroup.json'
        missing_proc = self._proc('0::/user.slice/other.service\n')
        saved = FC.write_stop_post(
            out,
            env={'SERVICE_RESULT': 'oom-kill', 'EXIT_CODE': 'killed', 'EXIT_STATUS': 'KILL'},
            proc_cgroup=missing_proc,
            cgroup_root=str(self.cg_root),
        )
        self.assertNotIn('cgroup', saved)
        self.assertEqual(saved['cgroup_error'], 'unit-killed-counters-unavailable')
        self.assertEqual(saved['note'], 'unit killed, counters unavailable')

        # Also when worker survived a SIGKILLed runner (completion.json actual_native_exit == -9)
        ctl2 = self.root / 'ctl-runner-killed'
        ctl2.mkdir()
        (ctl2 / 'completion.json').write_text(json.dumps({'actual_native_exit': -9}))
        saved2 = FC.write_stop_post(
            ctl2 / 'unit-cgroup.json',
            env={'SERVICE_RESULT': 'success', 'EXIT_CODE': 'exited', 'EXIT_STATUS': '0'},
            proc_cgroup=missing_proc,
            cgroup_root=str(self.cg_root),
        )
        self.assertEqual(saved2['cgroup_error'], 'unit-killed-counters-unavailable')
        self.assertEqual(saved2['note'], 'unit killed, counters unavailable')

    def test_stop_post_exception_stores_fixed_error_marker_only(self):
        ctl = self.root / 'ctl-err'
        ctl.mkdir()
        out = ctl / 'unit-cgroup.json'
        with mock.patch.object(FC, 'read_self', side_effect=RuntimeError('secret /home/alice/user-1000')):
            saved = FC.write_stop_post(out, env={'SERVICE_RESULT': 'signal', 'EXIT_CODE': 'killed', 'EXIT_STATUS': 'KILL'})
        self.assertEqual(saved['cgroup_error'], 'cgroup-read-failed')
        self.assertEqual(saved['note'], 'unit killed, counters unavailable')
        text = out.read_text()
        self.assertNotIn('RuntimeError', text)
        self.assertNotIn('secret', text)
        self.assertNotIn('/home/alice', text)

    def test_stop_post_refuses_symlink_target(self):
        ctl = self.root / 'ctl-sym'
        ctl.mkdir()
        victim = self.root / 'victim.txt'
        victim.write_text('keep')
        link = ctl / 'unit-cgroup.json'
        link.symlink_to(victim)
        with self.assertRaises(OSError):
            FC.write_stop_post(link, env={}, proc_cgroup=self._proc('0::' + self.UNIT_REL + '\n'),
                               cgroup_root=str(self.cg_root))
        self.assertEqual(victim.read_text(), 'keep')


class Readers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Path(self.tmp.name, 'runs', 'agent-1')
        self.app = Path(self.tmp.name, 'r', '20261118T000000Z-aaaa')
        self.run.mkdir(parents=True)
        self.app.mkdir(parents=True)

    def test_run_limits_merges_the_recorded_cgroup(self):
        (self.app / 'result.json').write_text(json.dumps({'cgroup': {
            'unit': 'ios-linux-app-h85-I-1.service',
            'files': {'memory.events': 'oom_kill 1\n', 'memory.peak': '10', 'memory.max': '20'}}}))
        entries = FRU.run_limits(self.run, str(self.app))
        self.assertEqual([(e['name'], e['hit'], e['owner']) for e in entries], [('unit-memory', True, 'canon')])
        self.assertIn('LIMIT HIT unit-memory', FRU.limit_text(entries[0]))

    def test_run_limits_read_controller_unit_cgroup_after_runner_sigkill(self):
        # Runner was SIGKILLed before reaching finally: result.json has no cgroup, only controller's unit-cgroup.json does.
        ctl = Path(self.tmp.name, 'controller-runs', LAUNCH_CTL)
        ctl.mkdir(parents=True, mode=0o700)
        ctl.parent.chmod(0o700)   # as launch.py makes them (SEC-2703 N-1)
        (ctl / 'unit-cgroup.json').write_text(json.dumps({
            'service_result': 'oom-kill', 'exit_code': 'killed', 'exit_status': 'KILL',
            'cgroup': {'unit': 'ios-linux-app-h85-I-1.service',
                       'files': {'memory.events': 'oom_kill 2\n', 'memory.peak': '9000', 'memory.max': '10000'}}}))
        (self.app / 'result.json').write_text(json.dumps({'status': 'started'}))
        s = {'unit': LAUNCH_UNIT}   # run show passes the run's session record

        # Even with app_run=None or unfinalized result.json, run_limits surfaces unit-memory hit
        with mock.patch.dict(os.environ, {'FROSTLINE_STATE': self.tmp.name}):
            entries = FRU.run_limits(self.run, str(self.app), s=s)
            self.assertEqual([(e['name'], e['hit'], e['count'], e['log']) for e in entries],
                             [('unit-memory', True, 2, 'unit-cgroup.json')])
            self.assertEqual(FRU.run_limits(self.run, None, s=s)[0]['count'], 2)


    def test_a_run_recorded_before_this_feature_changes_nothing(self):
        (self.app / 'result.json').write_text(json.dumps({'status': 'diagnostic-complete-ui-unpassed'}))
        self.assertEqual(FRU.run_limits(self.run, str(self.app)), [])
        self.assertEqual(FRU.run_limits(self.run, None), [])
        self.app.joinpath('result.json').unlink()
        self.assertEqual(FRU.run_limits(self.run, str(self.app)), [])

    def test_a_result_json_that_is_not_json_is_ignored(self):
        (self.run / 'result.json').write_text('not json')
        self.assertIsNone(FRU.recorded_cgroup(self.run / 'result.json'))
        self.assertEqual(FRU.cgroup_rows({'files': None}), [])

    def test_a_result_json_that_is_not_an_object_is_ignored_everywhere(self):
        # review: a list, a string, a number or null parsed fine and then failed on .get('cgroup')
        for text in ('[]', '["cgroup"]', '"cgroup"', '12', 'null', 'true'):
            (self.app / 'result.json').write_text(text)
            self.assertEqual(FRU.run_limits(self.run, str(self.app)), [], text)
            self.assertIsNone(FRU.recorded_cgroup(self.app / 'result.json'), text)


class UnitMemoryKillEndsTheSession(unittest.TestCase):
    """#2513 r2 (DESIGN-team-mem): device units have OOMPolicy=kill, so a memory kill ends the whole unit while run.sh waits on
    its bound; the session's supervisor (outside the unit) reads the unit's stop record and ends the session as out of memory."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name, 'runs', 'agent-1')
        self.ctl = Path(self.tmp.name, 'controller-runs', LAUNCH_CTL)   # the state root is self.tmp
        (self.run_dir / 'run').mkdir(parents=True)
        self.ctl.mkdir(parents=True, mode=0o700)
        self.ctl.parent.chmod(0o700)   # as launch.py makes them (SEC-2703 N-1)
        patch = mock.patch.dict(os.environ, {'FROSTLINE_STATE': self.tmp.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.session = {'id': 'sid1', 'run': str(self.run_dir), 'state': 'ready', 'unit': LAUNCH_UNIT}

    def stop_record(self, result: str, oom_kill: int = 1) -> None:
        files = {'memory.events': f'oom_kill {oom_kill}\noom_group_kill 1\n', 'memory.peak': '9000', 'memory.max': '10000'}
        (self.ctl / 'unit-cgroup.json').write_text(json.dumps({'service_result': result, 'cgroup': {
            'unit': LAUNCH_UNIT + '.service', 'files': files}}))

    def test_the_record_is_named_before_the_unit_writes_it(self) -> None:
        want = str(self.ctl / 'unit-cgroup.json')
        self.assertEqual(FRU.unit_record(self.session), want)   # the supervisor parks before the unit has ended
        self.assertIsNone(FRU.controller_cgroup(self.session))
        self.stop_record('oom-kill')
        self.assertEqual(FRU.controller_cgroup(self.session)['unit'], LAUNCH_UNIT + '.service')
        self.assertEqual(FRU.unit_record(dict(self.session, unit='ios-linux-app-h85-I-1')), '')   # not a launch unit name
        self.assertEqual(FRU.unit_record(dict(self.session, unit=None)), '')
        self.assertEqual(FRU.unit_record(None), '')
        with mock.patch.dict(os.environ, {'FROSTLINE_STATE': ''}):
            self.assertEqual(FRU.unit_record(self.session), '')   # never below the reader's own folder

    def test_an_oom_kill_record_gives_the_session_the_out_of_memory_reason(self) -> None:
        update = mock.Mock()
        self.assertFalse(FRU.unit_oom(self.session, update))   # a unit still running has no record
        for other in ('success', 'exit-code', 'signal', 'timeout'):
            self.stop_record(other, oom_kill=0)
            self.assertFalse(FRU.unit_oom(self.session, update), other)
        update.assert_not_called()
        self.stop_record('oom-kill')
        self.assertTrue(FRU.unit_oom(self.session, update))
        update.assert_called_once_with(reason=FRU.OOM_REASON)
        self.assertTrue(FRU.OOM_REASON.startswith('out of memory'))

    def test_status_and_run_show_say_the_memory_limit_was_hit(self) -> None:
        self.stop_record('oom-kill', oom_kill=3)
        entries = FRU.run_limits(self.run_dir, None, s=self.session)
        self.assertEqual([(e['name'], e['hit'], e['count']) for e in entries], [('unit-memory', True, 3)])
        self.assertIn('LIMIT HIT unit-memory', FRU.limit_text(entries[0]))

    @staticmethod
    def _core_fn(name: str) -> ast.FunctionDef:
        for n in ast.parse((HERE / 'frostline_core.py').read_text()).body:
            if isinstance(n, ast.FunctionDef) and n.name == name:
                return n
        raise AssertionError(name)

    def test_the_parked_supervisor_names_the_record(self) -> None:
        self.assertIn("'unit_record': FRU.unit_record(s)", ast.unparse(self._core_fn('_park_supervisor')))

    def test_both_supervisor_loops_stop_the_session_on_the_record(self) -> None:
        checks = [n.test.values for n in ast.walk(self._core_fn('_supervise_tail')) if isinstance(n, ast.If) and isinstance(n.test, ast.BoolOp)
                  and any(isinstance(v, ast.Call) and ast.unparse(v.func) == 'FRU.unit_oom' for v in n.test.values)]
        self.assertEqual(len(checks), 2, 'the parking loop and the watching loop')
        self.assertTrue(all(ast.unparse(values[0]) == 'stop_file.exists()' for values in checks), 'a stop is read first and wins')

    def test_a_stopped_unit_ends_a_ready_session_before_its_bound(self) -> None:
        """the app exited and the runner ended: run.sh would wait on the bound and the device would list as ready"""
        update, ready = mock.Mock(), dict(self.session, bound_end=time.time() + 300)
        self.assertFalse(FRU.unit_ended(ready, update))   # a unit still running has no record
        self.stop_record('success', oom_kill=0)
        self.assertFalse(FRU.unit_ended(dict(ready, state='stopping'), update))   # a stop already under way
        self.assertFalse(FRU.unit_ended(dict(ready, bound_end=time.time() - 1), update))   # run.sh ends the unit at its bound
        self.assertFalse(FRU.unit_ended(dict(ready, unit=None), update))
        update.assert_not_called()
        self.assertTrue(FRU.unit_ended(dict(ready, app_exit={'pid': 7}), update))
        update.assert_not_called()   # _supervise_end says 'app exited'
        self.assertTrue(FRU.unit_ended(ready, update))
        update.assert_called_once_with(reason=FRU.ENDED_REASON)

    def test_a_stopped_unit_ends_a_session_in_the_middle_of_a_relaunch(self) -> None:
        """a relaunch starts the app again inside the same unit: none comes once it stopped, and `down` waited for run.sh, which
        waited for a monitor that nobody had told to end"""
        update, midway = mock.Mock(), dict(self.session, state='relaunching', bound_end=time.time() + 300)
        self.assertFalse(FRU.unit_ended(midway, update))   # the unit runs
        self.stop_record('success', oom_kill=0)
        self.assertFalse(FRU.unit_ended(dict(midway, bound_end=time.time() - 1), update))
        self.assertTrue(FRU.unit_ended(midway, update))
        update.assert_not_called()   # end_reason says it: the server died, or the relaunch brought no app up
        with mock.patch.object(FRU, 'server_death', return_value={'pid': 5}):
            self.assertTrue(FRU.unit_ended(dict(midway, state='ready'), update))
        update.assert_not_called()   # nor is a dead server called a launch that ended

    def test_both_loops_and_the_parked_return_end_on_a_stopped_unit(self) -> None:
        checks = [ast.unparse(n.test) for n in ast.walk(self._core_fn('_supervise_tail')) if isinstance(n, ast.If)
                  and 'FRU.unit_oom' in ast.unparse(n.test)]
        self.assertEqual(checks, ['stop_file.exists() or FRU.unit_oom(s, update) or FRU.unit_ended(s, update)'] * 2)
        self.assertIn("rec.get('event') == 'unit-ended' and FRU.unit_ended(s, update)", ast.unparse(self._core_fn('_supervise_resume')))

    def test_a_kernel_oom_kill_counts_when_systemd_says_signal(self) -> None:
        update = mock.Mock()
        self.stop_record('signal', oom_kill=1)   # REV-SEC-2513 F1: the group kill's SIGCHLD can reach systemd before its OOM event
        self.assertTrue(FRU.unit_oom(self.session, update))
        update.assert_called_once_with(reason=FRU.OOM_REASON)
        (self.ctl / 'unit-cgroup.json').write_text(json.dumps({'service_result': 'signal', 'cgroup': {'files': ['oom_kill 1']}}))
        self.assertFalse(FRU.unit_oom(self.session, update))   # a record of the wrong shape is not an OOM, and not an error
        self.assertFalse(FRU.unit_oom(dict(self.session, unit=None), update))

    def test_the_live_unit_count_ends_the_session_without_a_record(self) -> None:
        """lab 12-10: a slice OOM's group kill reaches systemd in parts, and one in stop-post makes it SIGKILL the hook that
        writes the record; the unit's own memory.events, read while its cgroup is there, still ends the session"""
        uid, update = os.getuid(), mock.Mock()
        unit = Path(self.tmp.name, 'cg', f'user.slice/user-{uid}.slice/user@{uid}.service/app.slice/{LAUNCH_UNIT}.service')
        unit.mkdir(parents=True)
        session = self.session
        with mock.patch.object(FRU, 'CGROUP_FS', str(Path(self.tmp.name, 'cg'))):
            (unit / 'memory.events').write_text('low 0\nhigh 0\nmax 2\noom 0\noom_kill 0\noom_group_kill 0\n')
            self.assertFalse(FRU.unit_oom(session, update))   # a running unit
            (unit / 'memory.events').write_text('low 0\nhigh 0\nmax 9\noom 4\noom_kill 31\noom_group_kill 1\n')
            self.assertFalse(FRU.unit_oom(dict(session, unit=LAUNCH_UNIT[:-1] + 'f'), update))   # another unit's kill
            update.assert_not_called()
            (unit / 'memory.max').write_text('4294967296\n')
            (unit / 'memory.peak').write_text('4294901760\n')
            self.assertTrue(FRU.unit_oom(session, update))   # no record was written
        update.assert_called_once_with(reason=FRU.OOM_REASON)
        # root 12-10: the unit's counters are kept where the stop record goes, so run show keeps its unit-memory row
        saved = json.loads((self.ctl / 'unit-cgroup.json').read_text())
        self.assertEqual(saved['cgroup']['unit'], LAUNCH_UNIT + '.service')
        self.assertIn('oom_kill 31', saved['cgroup']['files']['memory.events'])
        self.assertEqual(saved['note'], FRU.SAVED_NOTE)
        self.assertIn('unit-memory', [r['name'] for r in FRU.run_limits(self.run_dir, None, s=session)])
        # never over a record the hook wrote, nor through a link
        (self.ctl / 'unit-cgroup.json').write_text(json.dumps({'service_result': 'oom-kill'}))
        with mock.patch.object(FRU, 'CGROUP_FS', str(Path(self.tmp.name, 'cg'))):
            self.assertTrue(FRU.unit_oom(session, update))
            self.assertEqual(json.loads((self.ctl / 'unit-cgroup.json').read_text()), {'service_result': 'oom-kill'})
            elsewhere = Path(self.tmp.name, 'elsewhere.json')
            (self.ctl / 'unit-cgroup.json').unlink()
            (self.ctl / 'unit-cgroup.json').symlink_to(elsewhere)
            self.assertTrue(FRU.unit_oom(session, update))
            self.assertFalse(elsewhere.exists())

    def _returns(self, fn: Callable[..., object], *args: object) -> object:
        """FN(*ARGS) run on a thread: a reader that waits on a FIFO fails the test instead of hanging the suite"""
        out: list[Any] = []
        t = threading.Thread(target=lambda: out.append(fn(*args)), daemon=True)
        t.start()
        t.join(5)
        self.assertFalse(t.is_alive(), f'{getattr(fn, "__name__", fn)} waited on a FIFO')
        return out[0]

    def test_a_link_or_a_fifo_at_either_file_is_refused(self) -> None:
        """REV-SEC-2513 F2: the supervisor loop reads both files every few seconds; a link is not followed and a FIFO is not
        waited on (the Go worker's reader refuses both the same way)"""
        record, launch = self.ctl / 'unit-cgroup.json', self.run_dir / 'run' / 'launch.stdout'
        launch.write_text('boot\n')
        elsewhere = Path(self.tmp.name, 'elsewhere.json')
        elsewhere.write_text(json.dumps({'service_result': 'oom-kill'}))
        update = mock.Mock()
        record.symlink_to(elsewhere)
        self.assertFalse(self._returns(FRU.unit_oom, self.session, update))
        record.unlink()
        os.mkfifo(record)
        self.assertFalse(self._returns(FRU.unit_oom, self.session, update))
        record.unlink()
        record.mkdir()   # not a regular file: refused, not an error in the loop
        self.assertFalse(FRU.unit_oom(self.session, update))
        update.assert_not_called()
        record.rmdir()
        self.stop_record('oom-kill')
        # SEC-2632 F1: RUN/run/launch.stdout is not read at all, a link or a FIFO there changes nothing
        moved = launch.with_name('moved.stdout')
        launch.rename(moved)
        launch.symlink_to(moved)
        self.assertEqual(self._returns(FRU.unit_record, self.session), str(record))
        launch.unlink()
        os.mkfifo(launch)
        recorded = self._returns(FRU.controller_cgroup, self.session)
        assert isinstance(recorded, dict)
        self.assertEqual(recorded['unit'], LAUNCH_UNIT + '.service')
        self.assertTrue(self._returns(FRU.unit_oom, self.session, update))

    def _end(self, session: dict[str, Any], stop_file: Path) -> list[dict[str, object]]:
        """the real _supervise_end, its housekeeping stubbed: the updates it made"""
        merged: list[dict[str, object]] = []

        def update(**kw: object) -> None:
            merged.append(kw)
            session.update(kw)
        env: dict[str, Any] = {
            'contextlib': __import__('contextlib'), 'subprocess': subprocess, 'time': time, 'reap_leftovers': lambda s: ([], []),
            'release_dead_mounts': lambda s: None, '_forward_dir': lambda: None, '_frame_logs_finish': lambda: None,
            'own_app_run': lambda s: None, 'auto_gc': lambda: None, 'R': None, '_as_recorded': lambda s: s}
        proc = mock.Mock()
        proc.poll.return_value = 0
        with mock.patch.dict(sys.modules, {'frostline_runs': FRU, 'frostline_forward': types.SimpleNamespace(listing=lambda d: None)}):
            exec(compile(ast.Module(body=[self._core_fn('_supervise_end')], type_ignores=[]), 'frostline_core.py', 'exec'), env)
            self.assertEqual(env['_supervise_end'](session, proc, stop_file, update), 0)
        return merged

    def test_the_end_reads_the_record_when_run_sh_exits_first(self) -> None:
        """REV-SEC-2513 F4/F8: run.sh (or the app-exit watcher) can beat the loop to the kill; the end still says out of memory"""
        stop_file = Path(self.tmp.name, 'stop-sid1')
        self.stop_record('oom-kill')
        session = dict(self.session, app_exit={'pid': 4242, 'exit_signal': 9})   # the app's pidfd fires before ExecStopPost
        self.assertEqual(self._end(session, stop_file)[-1]['reason'], FRU.OOM_REASON)
        stop_file.write_text('')   # a down that raced the kill keeps its reason
        self.assertEqual(self._end(dict(self.session), stop_file)[-1]['reason'], 'down')
        self.assertFalse(stop_file.exists())   # the end removes it
        self.stop_record('success', oom_kill=0)
        self.assertEqual(self._end(dict(self.session), stop_file)[-1]['reason'], 'app bound reached')

    def test_a_unit_oom_resume_stops_the_run_and_ends_out_of_memory(self) -> None:
        session = dict(self.session, runsh_pid=455)
        merged: list[dict[str, Any]] = []
        calls: list[Any] = []

        def merge(sid: str, s: dict[str, Any], kw: dict[str, Any], expect: object = None) -> None:
            merged.append(dict(kw))
            s.update(kw)

        def end(s: dict[str, Any], proc: object, stop_file: Path, update: object) -> int:
            calls.append(('end', s.get('reason'), s.get('state')))
            return 0
        proc = mock.Mock()
        proc.poll.return_value = None
        fake_fr = types.SimpleNamespace(read_sealed=lambda *a: {'event': 'unit-oom', 'framelogs': None}, AdoptedChild=lambda pid: proc)
        env: dict[str, Any] = {
            'Path': Path, 'STATE': Path(self.tmp.name), 'SS': mock.Mock(), 'DEVICE': None, 'json': json, 'time': time,
            'read_session': lambda: session, 'supervisor_merge': merge, '_framelogs_restore': lambda _: None,
            '_PeriodicSave': lambda s, run: mock.Mock(), '_psave_adopt': lambda *a: None, '_claim_bound_check': mock.Mock(),
            'stop_run': lambda s, p, **kw: calls.append('stop_run'), '_record_dead_app': lambda *a, **k: calls.append('dead-app'),
            '_supervise_end': end, 'G': types.SimpleNamespace(adopt_channel=lambda value: None)}
        with mock.patch.dict(sys.modules, {'frostline_resident': fake_fr, 'frostline_runs': FRU}):
            exec(compile(ast.Module(body=[self._core_fn('_supervise_resume')], type_ignores=[]), 'frostline_core.py', 'exec'), env)
            self.assertEqual(env['_supervise_resume']('sid1', 3, 'digest'), 0)
        self.assertEqual(merged, [{'reason': FRU.OOM_REASON}, {'state': 'stopping'}])
        self.assertEqual(calls, ['stop_run', ('end', FRU.OOM_REASON, 'stopping')])   # not recorded as an app that exited


    def _resume(self, event: str, session: dict[str, Any]) -> tuple[list[dict[str, Any]], list[Any]]:
        """_supervise_resume back from the parked Go worker with EVENT; no park, supervise_tail or Python loop is reachable
        from it (a call would raise NameError), so a hand-back the session does not take ends once and never loops"""
        merged: list[dict[str, Any]] = []
        calls: list[Any] = []

        def merge(sid: str, s: dict[str, Any], kw: dict[str, Any], expect: object = None) -> None:
            merged.append(dict(kw))
            s.update(kw)
        proc = mock.Mock()
        proc.poll.return_value = None
        fake_fr = types.SimpleNamespace(read_sealed=lambda *a: {'event': event, 'framelogs': None}, AdoptedChild=lambda pid: proc)
        env: dict[str, Any] = {
            'Path': Path, 'STATE': Path(self.tmp.name), 'SS': mock.Mock(), 'DEVICE': None, 'json': json, 'time': time,
            'read_session': lambda: session, 'supervisor_merge': merge, '_framelogs_restore': lambda _: None,
            '_PeriodicSave': lambda s, run: mock.Mock(), '_psave_adopt': lambda *a: None, '_claim_bound_check': mock.Mock(),
            'stop_run': lambda s, p, **kw: calls.append('stop_run'), '_record_dead_app': lambda *a, **k: calls.append('dead-app'),
            '_supervise_end': lambda s, *a: calls.append(('end', s.get('reason'), s.get('state'))) or 0,
            'G': types.SimpleNamespace(adopt_channel=lambda value: None)}
        with mock.patch.dict(sys.modules, {'frostline_resident': fake_fr, 'frostline_runs': FRU}):
            exec(compile(ast.Module(body=[self._core_fn('_supervise_resume')], type_ignores=[]), 'frostline_core.py', 'exec'), env)
            self.assertEqual(env['_supervise_resume']('sid1', 3, 'digest'), 0)
        return merged, calls

    def test_a_unit_ended_resume_ends_a_ready_session_once_and_otherwise_only_waits(self) -> None:
        self.stop_record('success', oom_kill=0)
        ready = dict(self.session, runsh_pid=455, bound_end=time.time() + 300)
        self.assertEqual(self._resume('unit-ended', ready), (
            [{'reason': FRU.ENDED_REASON}, {'state': 'stopping'}], ['stop_run', ('end', FRU.ENDED_REASON, 'stopping')]))
        # in the middle of a relaunch: the monitor is told to end as well
        self.assertEqual(self._resume('unit-ended', dict(self.session, state='relaunching', runsh_pid=455, bound_end=time.time() + 300)),
                         ([{'state': 'stopping'}], ['stop_run', ('end', None, 'stopping')]))
        # past its bound (run.sh is stopping the unit itself): no stop, no reason, one end that waits for run.sh
        self.assertEqual(self._resume('unit-ended', dict(self.session, runsh_pid=455, bound_end=time.time() - 1)),
                         ([], [('end', None, 'ready')]))

    def test_a_record_of_another_launch_never_ends_this_session(self) -> None:
        """the record is found only under this launch's own controller folder: its unit is minted once per supervisor start
        and launch.py makes that folder with an exclusive mkdir, so a folder (or record) already there refuses the launch"""
        self.stop_record('success', oom_kill=0)   # LAUNCH_UNIT's record: an earlier launch, as seen by the next one
        update, other = mock.Mock(), LAUNCH_UNIT[:-1] + ('0' if LAUNCH_UNIT[-1] != '0' else '1')
        self.assertFalse(FRU.unit_ended(dict(self.session, unit=other, bound_end=time.time() + 300), update))
        update.assert_not_called()
        launch = ast.unparse(ast.parse((STACK / 'runner' / 'launch.py').read_text()))
        self.assertIn('ctl.mkdir(mode=448)', launch)   # 0o700, no exist_ok
        self.assertIn("env['FROSTLINE_LAUNCH_UNIT'] = unit = FUN.new_name()", ast.unparse(self._core_fn('cmd_supervise')))

class KitShippedImports(unittest.TestCase):
    """P1: every tool imported or loaded by shipped kit tools must be in make_kit412.py's TOOLS list."""
    BUILDER = STACK / 'kit' / 'make_kit412.py'

    def _kit_tools(self):
        tree = ast.parse(self.BUILDER.read_text())
        assign = next(n for n in tree.body if isinstance(n, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == 'TOOLS' for t in n.targets))
        return [n for n in ast.literal_eval(assign.value) if n != 'frostline-resident']   # built by the kit (Go), not a source file

    def _run_make_kit_closure_check(self, stack_dir, tools_list):
        """Execute make_kit412.py's actual shipped-tool filename + AST import dependency check block."""
        tree = ast.parse(self.BUILDER.read_text())
        start = next(i for i, n in enumerate(tree.body)
                     if isinstance(n, ast.Assign) and any(getattr(t, 'id', '') == '_shipped' for t in n.targets))
        end = next(i for i in range(start, len(tree.body))
                   if isinstance(tree.body[i], ast.If) and getattr(tree.body[i].test, 'id', '') == '_missing')
        block = tree.body[start:end + 1]
        ns = {'TOOLS': tools_list, 'S': Path(stack_dir), 'STAGE': Path(stack_dir) / '.no-stage', '_re': re, '_ast': ast}   # #1085: the builder also reads the staged provider run.py when it is there
        exec(compile(ast.Module(body=block, type_ignores=[]), str(self.BUILDER), 'exec'), ns)

    def test_make_kit_ships_frostline_cgroup_and_every_imported_tool(self):
        tools = self._kit_tools()
        self.assertIn('frostline_cgroup.py', tools)
        # Real stack passes make_kit412.py's own filename + AST dependency check
        self._run_make_kit_closure_check(STACK, tools)
        # Also verify shipped runner/launch.py references only shipped tools
        shipped = set(tools) | {'kit_verify.py', 'frostline_derive.py'}
        launch_text = (STACK / 'runner' / 'launch.py').read_text(errors='replace')
        for m in re.finditer(r"with_name\('([\w.-]+\.py)'\)|tools/([\w.-]+\.py)", launch_text):
            name = m.group(1) or m.group(2)
            if (STACK / 'tools' / name).is_file():
                self.assertIn(name, shipped, 'launch.py loads unshipped tool %s' % name)

    def test_closure_check_fails_when_shipped_tool_imports_unshipped_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = Path(tmp) / 'stack'
            (st / 'tools').mkdir(parents=True)
            (st / 'runner').mkdir(parents=True)
            (st / 'tools' / 'shipped_mod.py').write_text('def f():\n    import unshipped_helper\n    return unshipped_helper\n')
            (st / 'tools' / 'unshipped_helper.py').write_text('X = 1\n')
            with self.assertRaises(SystemExit) as ctx:
                self._run_make_kit_closure_check(st, ['shipped_mod.py'])
            self.assertIn('unshipped_helper.py (imported by shipped_mod.py)', str(ctx.exception))

    def test_staged_kit_tools_import_frostline_cgroup_without_checkout_fallback(self):
        tools = self._kit_tools()
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / 'tools'
            stage.mkdir()
            for name in tools:
                if name == 'frostline-goru':   # a kit-time build product (goru-worker/build.sh), not a source file
                    continue
                shutil.copyfile(STACK / 'tools' / name, stage / name)
            script = (
                'import json, sys; sys.path.insert(0, sys.argv[1]); import frostline_runs as FRU; '
                'print(json.dumps([r["name"] for r in FRU.cgroup_rows({"files": {"memory.events": "oom_kill 1\\n"}})]))'
            )
            res = subprocess.run([sys.executable, '-I', '-B', '-c', script, str(stage)],
                                 cwd=tmp, capture_output=True, text=True, timeout=15)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(json.loads(res.stdout), ['unit-memory'])


def _parse_systemd_exec_words(text):
    """Parse a systemd Exec*= command line (after the leading `-:` prefix) with C-style double-quote unescaping."""
    words, i, n = [], 0, len(text)
    while i < n:
        while i < n and text[i] in ' \t':
            i += 1
        if i >= n:
            break
        buf = []
        while i < n and text[i] not in ' \t':
            if text[i] == '"':
                i += 1
                while i < n and text[i] != '"':
                    if text[i] == '\\' and i + 1 < n:
                        nxt = text[i + 1]
                        if nxt in ('\\', '"'):
                            buf.append(nxt)
                            i += 2
                        elif nxt == 'r':
                            buf.append('\r')
                            i += 2
                        elif nxt == 'n':
                            buf.append('\n')
                            i += 2
                        elif nxt == 't':
                            buf.append('\t')
                            i += 2
                        elif nxt == 'x' and i + 3 < n:
                            buf.append(chr(int(text[i + 2:i + 4], 16)))
                            i += 4
                        else:
                            raise AssertionError('unsupported escape \\%s' % nxt)
                    else:
                        buf.append(text[i])
                        i += 1
                if i >= n or text[i] != '"':
                    raise AssertionError('unterminated quote')
                i += 1
            else:
                buf.append(text[i])
                i += 1
        words.append(''.join(buf))
    return words


class LaunchExecStopPost(unittest.TestCase):
    """P2: canon/stack/runner/launch.py attaches ExecStopPost to the collected unit so counters survive SIGKILL."""
    LAUNCH_PY = STACK / 'runner' / 'launch.py'

    def setUp(self) -> None:   # SEC-2703 D-2: what the caller's shell names is no part of the launch these build
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        for name in ('FROSTLINE_LAUNCH_UNIT', 'FROSTLINE_DEVICE'):
            os.environ.pop(name, None)

    def _launch_ns(self, fl_home, fl_state, fake_run, personal: bool = False):
        import importlib.util
        import secrets
        import stat
        import time

        from frostline_tree import launch_prefix, launch_stable_view_key

        tree = ast.parse(self.LAUNCH_PY.read_text())
        want_fns = {'_systemd_exec_arg', '_ns_stop_post', 'cgroup_stop_post_property', 'installed_launch', 'tree_grant', 'staged_call', 'flag_value', 'private_dir', 'shut_own_dir', 'show_entry', 'resident_worker_path', 'child_env_to_file', 'service_client', 'ksm_plan', 'launch_names', 'view_tree_flags', 'held_store'}
        want_vars = {'INSTALLED_WORKER', 'FLMSL', 'KSM_ROOT', 'KSM_OWNER', 'DEVICE_SLICE', 'VIEW_TREES'}
        keep = [n for n in tree.body
                if (isinstance(n, ast.FunctionDef) and n.name in want_fns)
                or (isinstance(n, ast.Assign) and any(getattr(t, 'id', '') in want_vars for t in n.targets))]
        fake_sub = types.SimpleNamespace(run=fake_run)
        ns = {
            'Path': Path, 'json': json, 'os': os, 'secrets': secrets, 'stat': stat, 'time': time,
            'subprocess': fake_sub, 'sha': lambda p: '0' * 64, 'UNIT_MEMORY_MAX': 1 << 30,
            'FL_HOME': fl_home, 'FL_STATE': fl_state, 'FL_CACHE': fl_state / 'cache', 'launch_prefix': launch_prefix,
            'importlib': importlib, 'launch_stable_view_key': launch_stable_view_key,
            'FC': types.SimpleNamespace(store_trust=lambda: types.SimpleNamespace(active=lambda: personal), own_localhost=lambda tokens: self.own),
        }
        exec(compile(ast.Module(body=keep, type_ignores=[]), str(self.LAUNCH_PY), 'exec'), ns)
        return ns

    own = False   # frostline_config.own_localhost's answer

    def _run_installed_launch(self, fl_home, fl_state, *, stable: bool = False, personal: bool = False):
        fl_state.mkdir(parents=True, exist_ok=True)
        (fl_home / 'frostline').mkdir(parents=True, exist_ok=True)
        (fl_home / 'frostline' / 'PROVIDER-HEAD').write_text('deadbeef\n')
        captured = []

        def fake_run(cmd, **kw):
            captured.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, '', '')

        ns = self._launch_ns(fl_home, fl_state, fake_run, personal)
        import hashlib
        build_record = fl_state / 'build.json'
        build_record.write_text(json.dumps({'prefix': str(fl_state / 'dn-12345678/p')}))
        (fl_state / 'dn-12345678/p').mkdir(parents=True, mode=0o700, exist_ok=True)   # run.sh makes the launch's namespace before launch.py runs
        args = types.SimpleNamespace(app_directory='/app', app_seconds=60, xct=None, build_record=str(build_record),
                                     build_sha256=hashlib.sha256(build_record.read_bytes()).hexdigest())
        derived = {k: {'path': '/d/' + k, 'receipt_sha256': '2' * 64}
                   for k in ('runtime', 'font', 'coreglyphs', 'extra-fonts', 'icu', 'textinputui', 'runtime-transfer')}
        flags = ['--cpu-list', '0']
        if stable:
            runtime = fl_home / 'runtime'
            runtime.mkdir()
            receipt = runtime / 'receipt.json'
            receipt.write_text(json.dumps({'manifest_sha256': 'a' * 64}))
            derived['runtime'] = {'path': str(runtime), 'receipt_sha256': hashlib.sha256(receipt.read_bytes()).hexdigest()}
            rules = fl_home / 'frostline/runtime/ui-runtime-inputs/resource_view.py'
            rules.parent.mkdir(parents=True)
            rules.write_text('LS_VIEW_RULES = "rules"\n')
            flags += ['--view-ls-bundles', '--stable-simulator-root', '--runtime-base-layer-receipt', 'b' * 64]
        recipe = {'_machine': {'derived': derived}, 'dns_sd_serve': {'path': '/serve.py', 'sha256': '0' * 64},
                  'kit': {'recipe_content_sha256': '6' * 64}}   # #1067's FROSTLINE_OVERLAY_VERSION reads the kit record
        with mock.patch('builtins.print'):
            ns['installed_launch'](args, recipe, flags, '/runner.py', '3' * 64,
                                   '/core.json', '4' * 64, False, '/add', '5' * 64)
        sd_cmds = [c for c in captured if c and c[0] == 'systemd-run']
        self.assertEqual(len(sd_cmds), 1, captured)
        self.assertIn('--service-type=notify', sd_cmds[0])   # so that the launcher hides itself only once systemd has taken it (frostline_launch.taken)
        return sd_cmds[0], ns

    def test_a_launch_puts_its_folders_of_an_earlier_kit_right(self) -> None:
        """STATE/protected/views as 0.2.0 made it in a new state folder beside a store with the account's shared caches: 0755"""
        def folders(state: Path, mode: int) -> list[Path]:
            made = [state / 'protected' / n for n in ('views', 'dyld')]
            for d in made:
                (d / ('a' * 64)).mkdir(parents=True)
                d.chmod(mode)
            return made

        for mode, starts in ((0o755, True), (0o700, True), (0o775, False), (0o707, False)):
            with self.subTest(oct(mode)), tempfile.TemporaryDirectory() as tmp:
                views, dyld = folders(Path(tmp) / 'state', mode)
                if starts:
                    self._run_installed_launch(Path(tmp) / 'kit', Path(tmp) / 'state')
                    self.assertEqual([d.stat().st_mode & 0o7777 for d in (views, dyld)], [0o700, 0o700])
                    continue
                with self.assertRaisesRegex(SystemExit, 'views folder .* must be a directory of this user with mode 0700'):
                    self._run_installed_launch(Path(tmp) / 'kit', Path(tmp) / 'state')
                self.assertEqual(views.stat().st_mode & 0o7777, mode, 'somebody else could have written to it')
        with tempfile.TemporaryDirectory() as tmp:   # a link, and a folder of another account
            views, _dyld = folders(Path(tmp) / 'state', 0o755)
            elsewhere = Path(tmp) / 'elsewhere'
            views.rename(elsewhere)
            views.symlink_to(elsewhere)
            with self.assertRaisesRegex(SystemExit, 'views folder'):
                self._run_installed_launch(Path(tmp) / 'kit', Path(tmp) / 'state')
            self.assertEqual(elsewhere.stat().st_mode & 0o7777, 0o755)
            views.unlink()
            elsewhere.rename(views)
            shut = self._launch_ns(Path(tmp) / 'kit', Path(tmp) / 'state', None)['shut_own_dir']
            with mock.patch.object(os, 'getuid', return_value=os.getuid() + 1):
                shut(views)
            self.assertEqual(views.stat().st_mode & 0o7777, 0o755)

    def test_the_kits_helper_is_the_launchs_client_of_the_service(self) -> None:
        """without a Python for each request; a kit whose helper is another one than it was made with, or none, asks in Python"""
        import hashlib

        for pin, whose in ((None, 'python'), ('0' * 64, 'python'), (hashlib.sha256(b'helper').hexdigest(), 'helper')):
            with self.subTest(pin=pin), tempfile.TemporaryDirectory() as tmp:
                tools = Path(tmp) / 'kit/stack/tools'
                tools.mkdir(parents=True)
                helper = tools / 'frostline-resident'
                if pin:
                    helper.write_bytes(b'helper')
                    helper.chmod(0o755)
                    helper.with_name(helper.name + '.sha256').write_text(pin + '\n')
                cmd, _ = self._run_installed_launch(Path(tmp) / 'kit', Path(tmp) / 'state')
                client = [str(helper), 'launch'] if whose == 'helper' else [str(tools / 'frostline_launch.py')]
                for op in ('supervise', 'tree'):
                    at = cmd.index(op)
                    self.assertEqual(cmd[at - len(client):at], client)
                view = next(a for a in cmd if a.startswith('FROSTLINE_VIEW_MOUNT=')).partition('=')[2]
                self.assertEqual(json.loads(view), [str(helper), 'view', 'mount'] if whose == 'helper'
                                 else ['/usr/bin/python3', '-B', str(tools / 'frostline_tree.py'), 'view', 'mount'])
                self.assertIn(str(tools / 'frostline_launch.py'), next(a for a in cmd if 'ExecStopPost' in a), 'after the phone: as before')

    def test_the_tree_is_told_whether_its_device_has_a_localhost_of_its_own(self) -> None:
        for own in (False, True):
            with self.subTest(own=own), tempfile.TemporaryDirectory() as tmp, mock.patch.object(self, 'own', own):
                cmd, _ = self._run_installed_launch(Path(tmp) / 'kit', Path(tmp) / 'state')
                tree = cmd.index('tree')
                self.assertEqual(cmd[tree + 1] == '--own-localhost', own)
                self.assertEqual(cmd.count('--own-localhost'), int(own))

    def test_the_supervise_carries_the_trees_own_entries_and_the_service_takes_them(self) -> None:
        """each device tree shows only shared content and these (frostline_nsd parse_grant reads the grant exactly as written)"""
        import frostline_nsd as N

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'state'
            cmd, ns = self._run_installed_launch(root / 'kit', state, stable=True)
            raw = cmd[cmd.index('--grant') + 1].replace('$$', '$')
            grant = N.parse_grant(raw)
            paths = {('/'.join(e[1]), e[0]) for e in grant}
            self.assertIn(('dn-12345678', 'dir'), paths)
            self.assertIn(('frostline-apps', 'dir'), paths)
            self.assertIn(('appdata', 'dir'), paths)
            self.assertIn(('dir', ('frostline-apps',), ('dn-12345678', 'v', 'apps')), grant)
            self.assertIn(('dir', ('appdata',), ('dn-12345678', 'v', 'appdata')), grant)
            self.assertTrue(any(e[0] == 'dir' and e[1][0] == 'controller-runs' for e in grant))
            self.assertTrue(any(e[0] == 'dir' and e[1][0].startswith('sr-') for e in grant))
            self.assertTrue(any(e[1][0].startswith('.sr-lock-') for e in grant))
            # the spare build folder: the device's own protected/views/.ns-<hex>, bound at a fresh namespace name
            link = [e for e in grant if len(e) == 3 and e[2] == ('protected', 'views', '.ns-12345678')]
            self.assertEqual(len(link), 1)
            self.assertFalse([e for e in grant if e[0] == 'link'])
            self.assertTrue((state / 'protected/views/.ns-12345678').is_dir())
            self.assertTrue((state / 'dn-12345678/v/apps').is_dir())
            spare = [a for a in cmd if a.startswith('FROSTLINE_VIEW_BUILD_')]
            self.assertEqual(sorted(spare), [f'FROSTLINE_VIEW_BUILD_HOME={state}/protected/views/.ns-12345678',
                                             f'FROSTLINE_VIEW_BUILD_NS={state}/{link[0][1][0]}'])
            # nothing that holds other devices' entries is granted from itself
            self.assertFalse({p for p, _ in paths} & {'appdata/x', 'control', 'launch', 'secrets', 'controller-runs'})

    def test_a_tree_is_shown_its_secrets_folder_and_a_solo_launchs_trust_roots(self) -> None:
        """the launch secrets come in their own folder (the runner deletes the file on read there, nothing stays on disk) and a
        solo launch's trust roots are shown (a named device's are in its agent folder)"""
        import frostline_nsd as N

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'state'
            state.mkdir()
            ns = self._launch_ns(root / 'kit', state, lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, '', ''))
            prefix = state / 'dn-12345678/p'
            prefix.mkdir(parents=True)
            ctl = state / 'controller-runs/c1'
            argv = ['--run-name', 'r1', '--launch-secrets', str(state / 'secrets/sid1/launch.json'),
                    '--trust-roots', str(state / 'trust/roots')]
            grant, _ = ns['tree_grant'](state, argv, prefix, ctl, None, None)
            parsed = N.parse_grant(json.dumps(grant))
            self.assertIn(('dir', ('secrets', 'sid1')), parsed)
            self.assertIn(('dir', ('trust', 'roots')), parsed)
            self.assertFalse([e for e in parsed if e[1][0] == 'secrets' and e[0] == 'file'])
            # a device data folder the core made under umask 002 (0775) is the account's own: shown, not refused
            (state / 'appdata/d3').mkdir(parents=True)
            os.chmod(state / 'appdata/d3', 0o775)
            shown = []
            ns['show_entry'] = lambda kind, name, dn: shown.append((kind, name, dn))
            ns['tree_grant'](state, ['--run-name', 'r1', '--device-data', str(state / 'appdata/d3')], prefix, ctl, None, None)
            self.assertEqual(shown, [('appdata', 'd3/.frostline-indium', 'dn-12345678')])
            # frostline test's run config: its folder under STATE/runs is the device's own (12-14: every XCTest launch read
            # FileNotFoundError at run.py app_launch_receipt once the tree showed only its own state)
            xct = ['--run-name', 'r1', '--xct', str(state / 'runs/t1.test/config-0.json')]
            grant, _ = ns['tree_grant'](state, xct, prefix, ctl, None, None)
            self.assertIn(('dir', ('runs', 't1.test')), N.parse_grant(json.dumps(grant)))
            elsewhere = ['--run-name', 'r1', '--xct', str(state / 'other/config-0.json')]
            grant, _ = ns['tree_grant'](state, elsewhere, prefix, ctl, None, None)
            self.assertFalse([e for e in grant if e['path'].startswith(('runs', 'other'))])
            # a pbrec launch's record folder (made when missing): its recorded steps write there, nothing else of tmp is shown
            rec = ['--run-name', 'r1', '--prebuilt-record', str(state / 'tmp/frostline-prebuilt-record')]
            grant, _ = ns['tree_grant'](state, rec, prefix, ctl, None, None)
            self.assertTrue((state / 'tmp/frostline-prebuilt-record').is_dir())
            self.assertEqual([e for e in N.parse_grant(json.dumps(grant)) if e[1][0] == 'tmp'],
                             [('dir', ('tmp', 'frostline-prebuilt-record'))])
            grant, _ = ns['tree_grant'](state, ['--run-name', 'r1'], prefix, ctl, None, None)
            self.assertFalse([e for e in grant if e['path'].startswith('tmp')])
            # the folder the core staged the run's products and --same-path copies in before the run's launches existed
            # (device-io/<call>): shown to each launch whose run config names it, and nothing else of device-io (12-14: every
            # hosted XCUITest launch stopped at guest_policy "No such file or directory: <state>/device-io")
            (state / 'device-io/test-7/products').mkdir(parents=True)
            (state / 'device-io/test-8').mkdir(parents=True)
            cfg = state / 'runs/t1.test/config-0.json'
            cfg.parent.mkdir(parents=True)
            for staged, want in ((state / 'device-io/test-7', [('dir', ('device-io', 'test-7'))]),
                                 (state / 'device-io', []), (state / 'device-io/test-7/products', []),
                                 (state / 'runs/t1.test', []), (state / 'device-io/test-9', []), (None, [])):
                cfg.write_text(json.dumps({'mode': 'hosted', **({'staged': str(staged)} if staged else {})}))
                grant, _ = ns['tree_grant'](state, xct, prefix, ctl, None, None)
                with self.subTest(staged=staged):
                    self.assertEqual([e for e in N.parse_grant(json.dumps(grant)) if e[1][0] == 'device-io'], want)
            # only frostline test's own run config names it: not one elsewhere, nor one reached through a link
            cfg.write_text(json.dumps({'mode': 'hosted', 'staged': str(state / 'device-io/test-7')}))
            (state / 'other').mkdir()
            shutil.copy(cfg, state / 'other/config-0.json')
            (state / 'runs/t2.test').mkdir()
            os.symlink(cfg, state / 'runs/t2.test/config-0.json')
            for x in (state / 'other/config-0.json', state / 'runs/t2.test/config-0.json'):
                grant, _ = ns['tree_grant'](state, ['--run-name', 'r1', '--xct', str(x)], prefix, ctl, None, None)
                with self.subTest(xct=x):
                    self.assertFalse([e for e in grant if e['path'].startswith('device-io')])
            # frostline test names the folder in each launch's run config, the one the core staged the .xctestrun in
            body = (Path(__file__).resolve().parents[1] / 'frostline_commands/lifecycle.py').read_text()
            body = body[body.index('def _cmd_test('):]
            staged = body.index('io = host.R / "device-io"')
            staged = body.index('if xr.is_relative_to(io) and len(xr.relative_to(io).parts) > 1:', staged)
            named = body.index('cfg["staged"] = str(io / xr.relative_to(io).parts[0])', staged)
            self.assertLess(named, body.index('cpath.write_text('))
            # the call folder is the first below device-io, whichever folder of the products the .xctestrun is in
            io = state / 'device-io'
            for xr, want in ((io / 'test-7/products/a.xctestrun', 'test-7'), (io / 'test-7/products/sub/a.xctestrun', 'test-7'),
                             (io / 'a.xctestrun', None), (state / 'runs/a.xctestrun', None)):
                got = str(io / xr.relative_to(io).parts[0]) if xr.is_relative_to(io) and len(xr.relative_to(io).parts) > 1 else None
                self.assertEqual(got, want and str(io / want))
            # the launch side: a folder of another user, or no call folder at all, is never shown
            cfg.write_text(json.dumps({'mode': 'hosted', 'staged': str(io / 'test-7')}))
            self.assertEqual(ns['staged_call'](state, str(cfg)), io / 'test-7')
            with mock.patch.object(os, 'getuid', return_value=os.getuid() + 1):
                self.assertIsNone(ns['staged_call'](state, str(cfg)))
            for bad in (f'{io}/..', f'{io}/.', str(io)):
                cfg.write_text(json.dumps({'mode': 'hosted', 'staged': bad}))
                with self.subTest(staged=bad):
                    self.assertIsNone(ns['staged_call'](state, str(cfg)))
            # nor a run config in a linked run folder; one that is not a regular file (never blocking on a FIFO) or is past the
            # bound fails the launch, never a silent drop of the grant
            cfg.write_text(json.dumps({'mode': 'hosted', 'staged': str(io / 'test-7')}))
            os.symlink(cfg.parent, state / 'runs/t3.test')
            self.assertIsNone(ns['staged_call'](state, str(state / 'runs/t3.test/config-0.json')))
            os.mkfifo(state / 'runs/t1.test/config-1.json')
            (state / 'runs/t1.test/config-2.json').write_bytes(b' ' * ((16 << 20) + 1))
            for x in ('config-1.json', 'config-2.json'):
                with self.subTest(xct=x), self.assertRaises(SystemExit):
                    ns['staged_call'](state, str(state / 'runs/t1.test' / x))
            os.symlink(state / 'device-io/test-8', state / 'device-io/test-6')
            cfg.write_text(json.dumps({'mode': 'hosted', 'staged': str(state / 'device-io/test-6')}))
            grant, _ = ns['tree_grant'](state, xct, prefix, ctl, None, None)
            self.assertFalse([e for e in grant if e['path'].startswith('device-io')])
            named = ['--run-name', 'r1', '--trust-roots', str(state / 'frostline-agent/devices/d1/trust/roots')]
            grant, _ = ns['tree_grant'](state, named, prefix, ctl, None, None)
            self.assertFalse([e for e in grant if e['path'].startswith('trust')])

    def test_a_tree_is_shown_its_own_store_its_lock_and_the_device_cache_only(self) -> None:
        """of the device folder appdata/<device> a launch's tree is shown only its own store (the app's own caches in it), that
        store's lock file and the device's Indium cache, each made on the host first; never the device folder, which holds the
        other apps' stores"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'state'
            (state / 'appdata/d1/com.b').mkdir(parents=True)
            ns = self._launch_ns(root / 'kit', state, lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, '', ''))
            prefix = state / 'dn-12345678/p'
            prefix.mkdir(parents=True)
            shown = []
            ns['show_entry'] = lambda kind, name, dn: shown.append((kind, name, dn))
            data = state / 'appdata/d1'
            argv = ['--run-name', 'r1', '--device-data', str(data), '--app-data-store', str(data / 'com.a'),
                    '--geo-cache-dir', str(data / 'com.a/geo-cache')]
            grant, _ = ns['tree_grant'](state, argv, prefix, state / 'controller-runs/c1', None, None)
            names = [name for kind, name, dn in shown if kind == 'appdata' and dn == 'dn-12345678']
            self.assertEqual(len(names), len(shown))
            self.assertEqual(sorted(names), ['d1/.com.a.lock', 'd1/.frostline-indium', 'd1/com.a'])
            self.assertFalse((data / '.frostline-indium-daemon').exists())   # SEC-3490 F1: only a launch with Metal daemons sees theirs
            shown.clear()
            ns['tree_grant'](state, argv + ['--daemon-indium-cache', str(data / '.frostline-indium-daemon')], prefix,
                             state / 'controller-runs/c1', None, None)
            self.assertIn('d1/.frostline-indium-daemon', [name for kind, name, dn in shown])
            self.assertTrue((data / '.frostline-indium-daemon').is_dir())
            shown.clear()
            self.assertLess(names.index('d1/com.a'), names.index('d1/.com.a.lock'))   # a lock is shown beside its shown store
            self.assertFalse([e for e in grant if e['path'].startswith('appdata/')])
            self.assertTrue((data / '.com.a.lock').is_file())
            for d in ('com.a', '.frostline-indium'):
                self.assertTrue((data / d).is_dir() and not (data / d).is_symlink(), d)
            self.assertFalse((data / '.frostline-geo').exists())   # no device-wide map cache is made
            self.assertEqual(oct((data / 'com.a').stat().st_mode & 0o777), '0o700')
            # a store that is a link is refused before anything of it is shown
            (data / 'com.c').symlink_to('com.b')
            shown.clear()
            with self.assertRaises(SystemExit):
                ns['tree_grant'](state, ['--run-name', 'r1', '--app-data-store', str(data / 'com.c')], prefix,
                                 state / 'controller-runs/c1', None, None)
            self.assertEqual(shown, [])

    def test_each_app_s_tree_reaches_only_its_own_map_and_trust_caches(self) -> None:
        """two apps on one device: each launch's tree is shown its own store, where its own caches are, and never another app's
        caches or the old device-wide folder; the app's next launch reaches its own again"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'state'
            data = state / 'appdata/d1'
            for where, text in (('com.a/geo-cache/trustd/valid.sqlite3', 'a'), ('.frostline-geo/trustd/valid.sqlite3', 'old')):
                (data / where).parent.mkdir(parents=True)
                (data / where).write_text(text)
            ns = self._launch_ns(root / 'kit', state, lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, '', ''))
            prefix = state / 'dn-12345678/p'
            prefix.mkdir(parents=True)

            def reached(bundle: str) -> set[str]:
                """the cache files a launch of BUNDLE on d1 can reach through what its tree is shown of appdata"""
                shown = []
                ns['show_entry'] = lambda kind, name, dn: shown.append((kind, name))
                argv = ['--run-name', 'r1', '--device-data', str(data), '--app-data-store', str(data / bundle),
                        '--geo-cache-dir', str(data / bundle / 'geo-cache')]
                grant, _ = ns['tree_grant'](state, argv, prefix, state / 'controller-runs/c1', None, None)
                self.assertFalse([e for e in grant if e['path'].startswith('appdata/')])
                files = set()
                for kind, name in shown:
                    top = state / kind / name
                    files |= {p.read_text() for p in top.rglob('*') if p.is_file()} if top.is_dir() else set()
                return files

            self.assertEqual(reached('com.b'), set())
            self.assertEqual(reached('com.a'), {'a'})

    def test_installed_launch_pins_view_targets_in_supervisor_argv(self) -> None:
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'state'
            cmd, _ = self._run_installed_launch(root / 'kit', state, stable=True)
            identity = {'schema': 'lsd-content/1', 'runtime_tree': 'manifest:' + 'a' * 64,
                        'runtime_base_layer_receipt': 'b' * 64, 'additions_receipt': '5' * 64,
                        'namespace': str(state), 'view_ls_bundles': True, 'ls_view_rules': 'rules'}
            stable_key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
            launcher = str(root / 'kit/stack/tools/frostline_launch.py')
            args = cmd.index('--', cmd.index(launcher)) + 1   # what `supervise` hands frostline_tree.py host
            # `-`: this launch names no saved data, so its supervisor mounts no caches (launch.py held_store)
            self.assertEqual(cmd[args:args + 5],
                             [str(state), str(state / 'dn-12345678/p'), stable_key, '-', str(root / 'kit/stack/tools/frostline_launch.py')])

    def test_launch_in_the_launchers_namespace_has_no_sudo_and_no_new_privs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fl_home, fl_state = Path(tmp) / 'home', Path(tmp) / 'state'
            cmd, _ = self._run_installed_launch(fl_home, fl_state, personal=True)
            launcher = str(fl_home / 'stack/tools/frostline_launch.py')
            self.assertNotIn('sudo', ' '.join(cmd).replace('--property', ''))
            self.assertIn('--property=NoNewPrivileges=yes', cmd)   # every process of the unit: the core's admission relies on it
            self.assertIn('--property=OOMPolicy=kill', cmd)   # DESIGN-team-mem: one memory kill ends the whole device, not one of its processes
            self.assertIn('--property=KillMode=mixed', cmd)   # nothing that ignores a SIGTERM holds the unit for 90 s once its runner has ended
            self.assertFalse([a for a in cmd if a.startswith(('--property=WorkingDirectory=', '--property=StandardOutput='))])   # the supervisor makes them inside the namespace
            self.assertEqual(cmd[cmd.index(launcher):cmd.index(launcher) + 2], [launcher, 'supervise'])
            tree = cmd.index(launcher, cmd.index(launcher) + 1)
            self.assertEqual(cmd[tree:tree + 2], [launcher, 'tree'])
            rest = cmd[tree + 2:]   # the tree is the service's own program: the launcher passes it the worker script, its arguments and --env pairs
            self.assertNotIn('/usr/bin/env', cmd)
            sep = rest.index('--')
            pairs = rest[:sep]
            self.assertTrue(pairs and pairs[::2] == ['--env'] * (len(pairs) // 2), pairs)
            self.assertIn('FROSTLINE_STATE=' + str(fl_state), pairs[1::2])
            self.assertTrue(rest[sep + 1].endswith('/worker.py') and not rest[sep + 1].startswith('-'), rest[sep:])
            for prop in (a for a in cmd if a.startswith('--property=ExecStopPost=')):
                self.assertIn(launcher + ' enter --', prop)   # systemd runs these outside the namespace: each one joins it first

    def test_the_unit_hands_the_cores_memory_figure_to_its_supervise(self) -> None:
        # SEC-2510-12 MED-1 / REV-2510-12 N1: a team box's core sets FROSTLINE_ADMIT_RESERVE; the unit's supervise passes it on
        with tempfile.TemporaryDirectory() as tmp:
            fl_home, fl_state = Path(tmp) / 'home', Path(tmp) / 'state'
            launcher = str(fl_home / 'stack/tools/frostline_launch.py')
            with mock.patch.dict(os.environ, {'FROSTLINE_ADMIT_RESERVE': '3758096384:uncached'}):
                cmd, _ = self._run_installed_launch(fl_home, fl_state, personal=True)
            start = cmd[cmd.index(launcher):cmd.index('--', cmd.index(launcher))]
            self.assertEqual(start[start.index('--reserve') + 1], '3758096384:uncached')
            os.environ.pop('FROSTLINE_ADMIT_RESERVE', None)
            cmd, _ = self._run_installed_launch(Path(tmp) / 'home2', fl_state, personal=True)
            self.assertNotIn('--reserve', cmd)

    def test_up_queue_passes_its_bound_to_the_supervise_and_the_units_bound(self) -> None:
        """`up --queue S`: the unit's supervise waits in line up to S (FROSTLINE_ADMIT_QUEUE) and the unit's RuntimeMaxSec grows by S;
        without it the argv is today's. The deleted `LAUNCHER slots` precheck (an op that no longer exists) is never run."""
        with tempfile.TemporaryDirectory() as tmp:
            fl_state = Path(tmp) / 'state'
            launcher = str(Path(tmp) / 'home' / 'stack/tools/frostline_launch.py')
            with mock.patch.dict(os.environ, {'FROSTLINE_ADMIT_QUEUE': '600'}):
                cmd, _ = self._run_installed_launch(Path(tmp) / 'home', fl_state, personal=True)
            start = cmd[cmd.index(launcher):cmd.index('--', cmd.index(launcher))]
            self.assertEqual(start[start.index('--queue') + 1], '600')
            self.assertIn(f'--property=RuntimeMaxSec={1620 + 600}', cmd)
            for bad in ('0', '1801', 'x', '-5'):
                with mock.patch.dict(os.environ, {'FROSTLINE_ADMIT_QUEUE': bad}):
                    cmd, _ = self._run_installed_launch(Path(tmp) / ('home-' + bad), fl_state, personal=True)
                self.assertNotIn('--queue', cmd, bad)
            os.environ.pop('FROSTLINE_ADMIT_QUEUE', None)
            cmd, _ = self._run_installed_launch(Path(tmp) / 'home2', fl_state, personal=True)
            self.assertNotIn('--queue', cmd)
            self.assertIn('--property=RuntimeMaxSec=1620', cmd)

    def test_installed_launch_systemd_run_argv_carries_literal_exec_stop_post(self):
        with tempfile.TemporaryDirectory() as tmp:
            tricky = 'kit a%sb ${HOME} "q" \'s\' \\;c\rd'
            fl_home = Path(tmp) / tricky / 'home'
            fl_state = Path(tmp) / tricky / 'state'
            cmd, ns = self._run_installed_launch(fl_home, fl_state)
            self.assertIn('--collect', cmd)
            self.assertIn('--slice=app-frostline.slice', cmd)   # every device unit in the one device slice (DEV-BOX.md)
            props = [a for a in cmd if a.startswith('--property=ExecStopPost=')]
            self.assertEqual(len(props), 2, cmd)
            cgroup, cleanup = props
            self.assertIn('frostline_tree.py', cleanup)
            self.assertIn('cleanup', cleanup)
            # metal-16 SEC r2: the cleanup also gets the launch prefix (its frames/ launch secrets files go, even after a kill)
            cleanup_words = _parse_systemd_exec_words(cleanup[len('--property=ExecStopPost=-:'):])
            self.assertEqual(cleanup_words[-1], str(fl_state / 'dn-12345678/p'))
            self.assertEqual(cleanup_words[-4], 'cleanup')
            prop = cgroup
            self.assertTrue(prop.startswith('--property=ExecStopPost=-:'), prop)
            self.assertNotIn('\r', prop)
            words = _parse_systemd_exec_words(prop[len('--property=ExecStopPost=-:'):])
            # systemd runs it outside the account's namespace: it joins first
            self.assertEqual(words[:3], [str(fl_home / 'stack/tools/frostline_launch.py'), 'enter', '--'])
            words = words[3:]
            expected_tool = str(fl_home / 'stack/tools/frostline_cgroup.py')
            self.assertEqual(words[:5], ['/usr/bin/python3', '-B', '-I', expected_tool, '--stop-post'])
            self.assertTrue(words[5].startswith(str(fl_state / 'controller-runs')))
            self.assertTrue(words[5].endswith('/unit-cgroup.json'))
            self.assertIn('%s', words[3])
            self.assertIn('${HOME}', words[3])
            self.assertIn('\r', words[3])
            self.assertIn(';', words[3])
            self.assertIn('"', words[3])
            with self.assertRaises(ValueError):
                ns['_systemd_exec_arg']('bad\x00path')

            # Live systemd-run round-trip when a user manager is reachable on this host
            self._live_stop_post_round_trip(ns, Path(tmp))

    def test_a_slow_stop_post_writer_is_waited_for(self) -> None:
        # The post-merge check of 12-11 failed once at load: the old wait gave the unit's ExecStopPost python3 2.5 s to write its file.
        # A writer that takes 3 s stands in for that load; the wait is for the unit to be gone, up to STOP_POST_WAIT_S.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ns = self._launch_ns(root / 'kit', root / 'state', lambda *a, **kw: subprocess.CompletedProcess(a, 0, '', ''))
            if not self._live_stop_post_round_trip(ns, root, writer_delay_s=3.0):
                self.skipTest('no systemd user manager here')

    STOP_POST_WAIT_S = 30.0   # a pool runner at load 40 took past the old 2.5 s; a pass returns as soon as the unit is gone

    def _live_stop_post_round_trip(self, ns: dict, tmp: Path, writer_delay_s: float = 0.0) -> bool:
        """Run cgroup_stop_post_property's quoted tail as a real systemd user unit's ExecStopPost, with a dump script for the tool, and
        check the argv it got. -> False, having checked nothing, where no user manager is reachable."""
        import time

        probe = subprocess.run(['systemctl', '--user', 'show-environment'], capture_output=True, text=True, timeout=5)
        if probe.returncode != 0:
            return False
        dump = tmp / 'dump.py'
        dump.write_text(f'import json, sys, time; time.sleep({writer_delay_s!r}); open(sys.argv[1], "w").write(json.dumps(sys.argv[2:]))\n')
        rec_out = tmp / 'argv-out.json'
        want_tool = str(tmp / 't a%sb ${HOME} "q" \'s\' \\;c\rd.py')
        want_out = str(tmp / 'o a%sb ${HOME} "q" \'s\' \\;c\rd.json')
        real_prop = ns['cgroup_stop_post_property'](want_tool, want_out)
        # Replace the interpreter invocation with dump.py while keeping the exact quoted tail from launch.py
        prefix = '--property=ExecStopPost=-:/usr/bin/python3 -B -I '
        self.assertTrue(real_prop.startswith(prefix), real_prop)
        tail = real_prop[len(prefix):]
        test_prop = '--property=ExecStopPost=-:/usr/bin/python3 -B -I %s %s %s' % (
            ns['_systemd_exec_arg'](dump), ns['_systemd_exec_arg'](rec_out), tail)
        unit = 'ios-linux-app-argvtest-%d-%d' % (os.getpid(), int(writer_delay_s * 1000))
        r = subprocess.run(['systemd-run', '--user', '--unit=' + unit, '--collect', '--service-type=exec',
                            test_prop, '/bin/true'], capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 0, r.stderr)

        def journal() -> str:
            j = subprocess.run(['journalctl', '--user', '--no-pager', '-o', 'cat', '-n', '20', '-u', unit + '.service'],
                               capture_output=True, text=True, timeout=15)
            return j.stdout.strip() or j.stderr.strip()

        # --collect unloads the unit once ExecStopPost has ended (whatever it exited with: the '-' prefix), so its file is whole by then
        state, started = '', time.monotonic()
        while True:
            show = subprocess.run(['systemctl', '--user', 'show', '--property=LoadState,ActiveState,SubState,Result', unit + '.service'],
                                  capture_output=True, text=True, timeout=15)
            if 'LoadState=not-found' in show.stdout:
                break
            state = show.stdout.strip().replace('\n', ' ')
            if time.monotonic() - started > self.STOP_POST_WAIT_S:
                self.fail(f'the unit was still there {self.STOP_POST_WAIT_S:.0f} s after it started: {state}\n{journal()}')
            time.sleep(0.05)
        self.assertTrue(rec_out.exists(), f'ExecStopPost did not write argv dump (the unit ended; last state: {state or "none seen"})\n{journal()}')
        self.assertEqual(json.loads(rec_out.read_text()), [want_tool, '--stop-post', want_out])
        return True


RUN_PY = HERE.parents[2] / 'runtime' / 'app-runner' / 'run.py'
UNIT = '/user.slice/user-1000.slice/user@1000.service/app.slice/ios-linux-app-h85-I-1.service'


def run_py_defs(fake_open):
    """CGROUP_FILES, unit_cgroup and record_unit_cgroup from run.py's source (run.py itself needs the lab runtime to import)"""
    tree = ast.parse(RUN_PY.read_text())
    keep = [n for n in tree.body if (isinstance(n, ast.Assign) and any(getattr(t, 'id', '') == 'CGROUP_FILES' for t in n.targets))
            or (isinstance(n, ast.FunctionDef) and n.name in ('unit_cgroup', 'record_unit_cgroup'))]
    ns = {'open': fake_open}
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(RUN_PY), 'exec'), ns)
    return ns


class FakeFs:
    """open() over a dict {path: text | Exception}"""
    def __init__(self, files):
        self.files = files

    def __call__(self, path, *args, **kw):
        if path not in self.files:
            raise FileNotFoundError(path)
        v = self.files[path]
        if isinstance(v, Exception):
            raise v
        import io
        return io.StringIO(v)


class RunPyTeardown(unittest.TestCase):
    """runtime/app-runner/run.py: the cgroup read at stop walks up to the unit, omits raw paths/exception text,
    and can never lose the run record."""
    GOOD = {'/proc/self/cgroup': '0::' + UNIT + '\n', '/sys/fs/cgroup' + UNIT + '/memory.events': 'oom_kill 1\n',
            '/sys/fs/cgroup' + UNIT + '/memory.max': '20\n'}

    def test_the_units_own_cgroup_is_read_without_raw_path_or_uid(self):
        ns = run_py_defs(FakeFs(self.GOOD))
        got = ns['unit_cgroup']()
        self.assertEqual(got['unit'], 'ios-linux-app-h85-I-1.service')
        self.assertNotIn('path', got)
        self.assertNotIn('user-1000', json.dumps(got))
        self.assertEqual(sorted(got['files']), ['memory.events', 'memory.max'])

    def test_runner_in_child_cgroup_and_nested_lookalike_anchors_to_enclosing_unit(self):
        files = {'/proc/self/cgroup': '0::' + UNIT + '/sub/runner\n',
                 '/sys/fs/cgroup' + UNIT + '/memory.events': 'oom_kill 3\n',
                 '/sys/fs/cgroup' + UNIT + '/sub/runner/memory.events': 'oom_kill 0\n'}
        got = run_py_defs(FakeFs(files))['unit_cgroup']()
        self.assertEqual(got['unit'], 'ios-linux-app-h85-I-1.service')
        self.assertNotIn('path', got)
        self.assertEqual(got['files']['memory.events'], 'oom_kill 3\n')
        # A nested lookalike child (`ios-linux-app-other.service`) must not shadow the enclosing launch unit
        nested = {'/proc/self/cgroup': '0::' + UNIT + '/sub/ios-linux-app-other.service\n',
                  '/sys/fs/cgroup' + UNIT + '/memory.events': 'oom_kill 3\n',
                  '/sys/fs/cgroup' + UNIT + '/sub/ios-linux-app-other.service/memory.events': 'oom_kill 88\n'}
        got_nested = run_py_defs(FakeFs(nested))['unit_cgroup']()
        self.assertEqual(got_nested['unit'], 'ios-linux-app-h85-I-1.service')
        self.assertEqual(got_nested['files']['memory.events'], 'oom_kill 3\n')

    def test_mountinfo_skips_subtree_and_empty_mounts_with_octal_unescaping(self):
        mountinfo = (
            '20 1 0:20 / /tmp rw - tmpfs tmpfs rw\n'
            '30 1 0:30 /user.slice/other.slice /mnt/other\\040sub rw - cgroup2 none rw\n'
            '31 1 0:30 / /mnt/empty\\040cg rw - cgroup2 none rw\n'
            '32 1 0:30 / /mnt/full\\040cg rw - cgroup2 none rw\n'
        )
        files = {'/proc/self/cgroup': '0::' + UNIT + '\n',
                 '/proc/self/mountinfo': mountinfo,
                 '/mnt/full cg' + UNIT + '/memory.events': 'oom_kill 5\n'}
        got = run_py_defs(FakeFs(files))['unit_cgroup']()
        self.assertEqual(got['unit'], 'ios-linux-app-h85-I-1.service')
        self.assertEqual(got['files']['memory.events'], 'oom_kill 5\n')
        # Delegated subtree mount whose mount root covers the unit
        del_files = {
            '/proc/self/cgroup': '0::' + UNIT + '\n',
            '/proc/self/mountinfo': '40 1 0:30 /user.slice/user-1000.slice /mnt/del\\040cg rw - cgroup2 none rw\n',
            '/mnt/del cg/user@1000.service/app.slice/ios-linux-app-h85-I-1.service/memory.events': 'oom_kill 6\n',
        }
        got_del = run_py_defs(FakeFs(del_files))['unit_cgroup']()
        self.assertEqual(got_del['unit'], 'ios-linux-app-h85-I-1.service')
        self.assertEqual(got_del['files']['memory.events'], 'oom_kill 6\n')

    def test_the_guard_rejects_non_unit_cgroups_and_v1_hierarchies(self):
        for rel in ('/user.slice/other.service', '/user.slice/foo-ios-linux-app-x.service',
                    '/user.slice/ios-linux-app-x/inner.scope', '/',
                    '/user.slice/../ios-linux-app-h85-I-1.service'):
            ns = run_py_defs(FakeFs({'/proc/self/cgroup': '0::%s\n' % rel, '/sys/fs/cgroup' + rel + '/memory.events': 'oom_kill 1\n'}))
            self.assertIsNone(ns['unit_cgroup'](), rel)
        # v1-only file whose last line matches a real unit name: must still return None without 0::
        v1_only = {'/proc/self/cgroup': '1:name=systemd:/user.slice\n12:memory:' + UNIT + '\n',
                   '/sys/fs/cgroup' + UNIT + '/memory.events': 'oom_kill 1\n'}
        self.assertIsNone(run_py_defs(FakeFs(v1_only))['unit_cgroup']())
        # Mixed v1/v2 file where a trailing v1 line points at another unit with different counters:
        # removing `if x.startswith('0::')` changes the sampled unit/counters
        wrong = '/user.slice/user-1000.slice/user@1000.service/app.slice/ios-linux-app-v1-wrong.service'
        mixed = {'/proc/self/cgroup': '0::' + UNIT + '\n12:memory:' + wrong + '\n',
                 '/sys/fs/cgroup' + UNIT + '/memory.events': 'oom_kill 1\n',
                 '/sys/fs/cgroup' + wrong + '/memory.events': 'oom_kill 99\n'}
        got = run_py_defs(FakeFs(mixed))['unit_cgroup']()
        self.assertIsNotNone(got)
        self.assertEqual(got['unit'], 'ios-linux-app-h85-I-1.service')
        self.assertEqual(got['files']['memory.events'], 'oom_kill 1\n')

    def test_an_unreadable_proc_file_or_counter_is_a_none_or_a_missing_file_never_a_raise(self):
        bad = UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid start byte')
        self.assertIsNone(run_py_defs(FakeFs({'/proc/self/cgroup': bad}))['unit_cgroup']())
        files = dict(self.GOOD, **{'/sys/fs/cgroup' + UNIT + '/memory.events': bad})
        got = run_py_defs(FakeFs(files))['unit_cgroup']()
        self.assertEqual(sorted(got['files']), ['memory.max'])

    def test_teardown_exception_isolation_records_fixed_error_marker_only(self):
        ns = run_py_defs(FakeFs(self.GOOD))
        record = {'status': 'x'}
        ns['unit_cgroup'] = mock_raises(RuntimeError('secret /home/alice/user-1000'))
        ns['record_unit_cgroup'](record)   # must not raise
        self.assertEqual(record['status'], 'x')
        self.assertNotIn('cgroup', record)
        self.assertEqual(record['cgroup_error'], 'cgroup-read-failed')
        self.assertNotIn('RuntimeError', record['cgroup_error'])
        self.assertNotIn('secret', record['cgroup_error'])
        ok = {}
        run_py_defs(FakeFs(self.GOOD))['record_unit_cgroup'](ok)
        self.assertEqual(ok['cgroup']['unit'], 'ios-linux-app-h85-I-1.service')
        self.assertNotIn('path', ok['cgroup'])
        self.assertNotIn('cgroup_error', ok)

    def test_teardown_calls_the_guarded_helper_before_save(self):
        tree = ast.parse(RUN_PY.read_text())
        raw = [(n, f) for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) for n in ast.walk(f)
               if isinstance(n, ast.Call) and getattr(n.func, 'id', '') == 'unit_cgroup']
        self.assertEqual([f.name for n, f in raw], ['record_unit_cgroup'])   # nothing else calls the raw reader
        main = next(f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name == 'main')

        def called(stmt, name):
            return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) and getattr(stmt.value.func, 'id', '') == name
        # go-device-worker r2: main()'s finally is _runner_end() (also the end of a resumed runner)
        end = next(f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name == '_runner_end')
        finals = [t.finalbody for t in ast.walk(main) if isinstance(t, ast.Try)]
        self.assertTrue(any(isinstance(x, ast.Expr) and isinstance(x.value, ast.Call) and getattr(x.value.func, 'id', '') == '_runner_end'
                            for body in finals for x in body), 'main() has no finally that calls _runner_end()')
        body = end.body
        if any(called(x, 'record_unit_cgroup') for x in body):
            at = next(i for i, x in enumerate(body) if called(x, 'record_unit_cgroup'))
            saves = [i for i, x in enumerate(body) if called(x, 'save')]
            self.assertTrue(saves and at < saves[0], 'the cgroup read must come before save() in the same finally')
            return
        self.fail('_runner_end() does not call record_unit_cgroup(record)')


def mock_raises(error):
    def fn():
        raise error
    return fn


if __name__ == '__main__':
    unittest.main()
