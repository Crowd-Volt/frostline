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
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
STACK = HERE.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_cgroup as FC    # noqa: E402
import frostline_runs as FRU     # noqa: E402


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

    def test_run_limits_and_doctor_read_controller_unit_cgroup_after_runner_sigkill(self):
        # Runner was SIGKILLed before reaching finally: result.json has no cgroup, only controller's unit-cgroup.json does.
        ctl = Path(self.tmp.name, 'controller-runs', 'app-h85-I-1')
        ctl.mkdir(parents=True)
        (ctl / 'unit-cgroup.json').write_text(json.dumps({
            'service_result': 'oom-kill', 'exit_code': 'killed', 'exit_status': 'KILL',
            'cgroup': {'unit': 'ios-linux-app-h85-I-1.service',
                       'files': {'memory.events': 'oom_kill 2\n', 'memory.peak': '9000', 'memory.max': '10000'}}}))
        (self.run / 'run').mkdir(parents=True)
        (self.run / 'run' / 'launch.stdout').write_text(json.dumps({'controller': str(ctl), 'unit': 'ios-linux-app-h85-I-1'}) + '\n')
        (self.app / 'result.json').write_text(json.dumps({'status': 'started'}))

        # Even with app_run=None or unfinalized result.json, run_limits surfaces unit-memory hit
        entries = FRU.run_limits(self.run, str(self.app))
        self.assertEqual([(e['name'], e['hit'], e['count'], e['log']) for e in entries],
                         [('unit-memory', True, 2, 'unit-cgroup.json')])
        self.assertEqual(FRU.run_limits(self.run, None)[0]['count'], 2)

        # Doctor discovers controller unit-cgroup.json via launch.stdout and reports limit:unit-memory
        out = Path(self.tmp.name, 'out-sigkill')
        p = subprocess.run([sys.executable, '-B', str(HERE / 'frostline_doctor.py'), str(self.run), '-o', str(out)],
                           capture_output=True, text=True, timeout=120,
                           env={'OS_ACTIVITY_MODE': 'disable', 'PATH': '/usr/bin:/bin'})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        top = json.loads(p.stdout.strip().splitlines()[-1])['runs'][0]
        self.assertTrue(any('unit-memory' in x for x in top['limits_hit']), top)
        r = json.loads(next(out.rglob('doctor.json')).read_text())
        r = r['runs'][0] if 'runs' in r else r
        f = {x['key']: x for x in r['findings']}
        self.assertEqual((f['limit:unit-memory']['severity'], f['limit:unit-memory']['owner'],
                          f['limit:unit-memory']['count']), ('hang', 'canon', 2))

    def test_doctor_notes_unit_killed_counters_unavailable(self):
        ctl = Path(self.tmp.name, 'controller-runs', 'app-h85-I-unavail')
        ctl.mkdir(parents=True)
        (ctl / 'unit-cgroup.json').write_text(json.dumps({
            'service_result': 'oom-kill', 'exit_code': 'killed', 'exit_status': 'KILL',
            'cgroup_error': 'unit-killed-counters-unavailable',
            'note': 'unit killed, counters unavailable'}))
        (self.run / 'run').mkdir(parents=True)
        (self.run / 'run' / 'launch.stdout').write_text(json.dumps({'controller': str(ctl), 'unit': 'ios-linux-app-h85-I-unavail'}) + '\n')
        out = Path(self.tmp.name, 'out-unavail')
        p = subprocess.run([sys.executable, '-B', str(HERE / 'frostline_doctor.py'), str(self.run), '-o', str(out)],
                           capture_output=True, text=True, timeout=120,
                           env={'OS_ACTIVITY_MODE': 'disable', 'PATH': '/usr/bin:/bin'})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        r = json.loads(next(out.rglob('doctor.json')).read_text())
        r = r['runs'][0] if 'runs' in r else r
        self.assertTrue(any('unit killed, counters unavailable' in n for n in r.get('parser_notes', [])), r.get('parser_notes'))

    def test_a_run_recorded_before_this_feature_changes_nothing(self):
        (self.app / 'result.json').write_text(json.dumps({'status': 'diagnostic-complete-ui-unpassed'}))
        self.assertEqual(FRU.run_limits(self.run, str(self.app)), [])
        self.assertEqual(FRU.run_limits(self.run, None), [])
        self.app.joinpath('result.json').unlink()
        self.assertEqual(FRU.run_limits(self.run, str(self.app)), [])

    def test_only_result_and_unit_cgroup_json_carry_the_counters(self):
        cg = {'cgroup': {'files': {'pids.events': 'max 1\n', 'pids.peak': '50', 'pids.max': '64'}}}
        (self.run / 'result.json').write_text(json.dumps(cg))
        (self.run / 'other.json').write_text(json.dumps(cg))
        (self.run / 'stderr.log').write_text('quiet\n')
        files = [self.run / 'result.json', self.run / 'other.json', self.run / 'stderr.log']
        self.assertEqual([r['name'] for r in FRU.cgroup_rows_of_files(files)], ['unit-pids'])
        self.assertEqual(FRU.cgroup_rows_of_files([]), [])

    def test_a_result_json_that_is_not_json_is_ignored(self):
        (self.run / 'result.json').write_text('not json')
        self.assertEqual(FRU.cgroup_rows_of_files([self.run / 'result.json']), [])
        self.assertEqual(FRU.cgroup_rows({'files': None}), [])

    def test_doctor_puts_a_cgroup_oom_kill_first(self):
        out = Path(self.tmp.name, 'out')
        root = Path(self.tmp.name, 'rec')
        (root / 'app').mkdir(parents=True)
        (root / 'app' / 'stderr.log').write_text('quiet\n')
        (root / 'app' / 'result.json').write_text(json.dumps({'cgroup': {
            'unit': 'ios-linux-app-h85-I-1.service',
            'files': {'memory.events': 'oom_kill 3\n', 'memory.peak': '9000', 'memory.max': '10000'}}}))
        p = subprocess.run([sys.executable, '-B', str(HERE / 'frostline_doctor.py'), str(root), '-o', str(out)],
                           capture_output=True, text=True, timeout=120,
                           env={'OS_ACTIVITY_MODE': 'disable', 'PATH': '/usr/bin:/bin'})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        top = json.loads(p.stdout.strip().splitlines()[-1])['runs'][0]
        self.assertTrue(any('unit-memory' in x for x in top['limits_hit']), top)
        r = json.loads(next(out.rglob('doctor.json')).read_text())
        r = r['runs'][0] if 'runs' in r else r
        f = {x['key']: x for x in r['findings']}
        self.assertEqual((f['limit:unit-memory']['severity'], f['limit:unit-memory']['owner'],
                          f['limit:unit-memory']['count']), ('hang', 'canon', 3))

    def test_a_result_json_that_is_not_an_object_is_ignored_everywhere(self):
        # review: a list, a string, a number or null parsed fine and then failed on .get('cgroup')
        for text in ('[]', '["cgroup"]', '"cgroup"', '12', 'null', 'true'):
            (self.app / 'result.json').write_text(text)
            self.assertEqual(FRU.run_limits(self.run, str(self.app)), [], text)
            self.assertEqual(FRU.cgroup_rows_of_files([self.app / 'result.json']), [], text)
            self.assertIsNone(FRU.recorded_cgroup(self.app / 'result.json'), text)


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

    def _launch_ns(self, fl_home, fl_state, fake_run, personal: bool = False):
        import importlib.util
        import secrets
        import stat
        import time

        from frostline_tree import launch_prefix, launch_stable_view_key

        tree = ast.parse(self.LAUNCH_PY.read_text())
        want_fns = {'_systemd_exec_arg', '_ns_stop_post', 'cgroup_stop_post_property', 'installed_launch', 'resident_worker_path', 'child_env_to_file', 'ksm_plan', 'launch_names'}
        want_vars = {'INSTALLED_WORKER', 'FLMSL', 'KSM_ROOT', 'KSM_OWNER'}
        keep = [n for n in tree.body
                if (isinstance(n, ast.FunctionDef) and n.name in want_fns)
                or (isinstance(n, ast.Assign) and any(getattr(t, 'id', '') in want_vars for t in n.targets))]
        fake_sub = types.SimpleNamespace(run=fake_run)
        ns = {
            'Path': Path, 'json': json, 'os': os, 'secrets': secrets, 'stat': stat, 'time': time,
            'subprocess': fake_sub, 'sha': lambda p: '0' * 64, 'UNIT_MEMORY_MAX': 1 << 30,
            'FL_HOME': fl_home, 'FL_STATE': fl_state, 'FL_CACHE': fl_state / 'cache', 'launch_prefix': launch_prefix,
            'importlib': importlib, 'launch_stable_view_key': launch_stable_view_key,
            'FC': types.SimpleNamespace(store_trust=lambda: types.SimpleNamespace(active=lambda: personal)),
        }
        exec(compile(ast.Module(body=keep, type_ignores=[]), str(self.LAUNCH_PY), 'exec'), ns)
        return ns

    def _run_installed_launch(self, fl_home, fl_state, *, stable: bool = False, personal: bool = False):
        fl_state.mkdir(parents=True, exist_ok=True)
        (fl_home / 'frostline').mkdir(parents=True, exist_ok=True)
        (fl_home / 'frostline' / 'PROVIDER-HEAD').write_text('deadbeef\n')
        captured = []

        def fake_run(cmd, **kw):
            captured.append(list(cmd))
            if cmd[1:2] == ['slots'] and self.slots_refusal:   # the launcher client asked the arbiter for a device slot
                return subprocess.CompletedProcess(cmd, 3, '', self.slots_refusal)
            return subprocess.CompletedProcess(cmd, 0, '', '')

        ns = self._launch_ns(fl_home, fl_state, fake_run, personal)
        import hashlib
        build_record = fl_state / 'build.json'
        build_record.write_text(json.dumps({'prefix': str(fl_state / 'dn-12345678/p')}))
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
        return sd_cmds[0], ns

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
            self.assertEqual(cmd[args:args + 4],
                             [str(state), str(state / 'dn-12345678/p'), stable_key, str(root / 'kit/stack/tools/frostline_launch.py')])

    def test_launch_in_the_launchers_namespace_has_no_sudo_and_no_new_privs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fl_home, fl_state = Path(tmp) / 'home', Path(tmp) / 'state'
            cmd, _ = self._run_installed_launch(fl_home, fl_state, personal=True)
            launcher = str(fl_home / 'stack/tools/frostline_launch.py')
            self.assertNotIn('sudo', ' '.join(cmd).replace('--property', ''))
            self.assertIn('--property=NoNewPrivileges=yes', cmd)   # every process of the unit: the core's admission relies on it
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

    slots_refusal = ''

    def test_a_team_boxs_full_slots_stop_the_launch_before_systemd_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fl_home, fl_state = Path(tmp) / 'home', Path(tmp) / 'state'
            self.slots_refusal = 'alice already runs 2 devices, the limit for this account'
            self.addCleanup(setattr, self, 'slots_refusal', '')
            with self.assertRaises(SystemExit) as caught:
                self._run_installed_launch(fl_home, fl_state, personal=True)
            self.assertIn('the limit for this account', str(caught.exception))

    def test_installed_launch_systemd_run_argv_carries_literal_exec_stop_post(self):
        with tempfile.TemporaryDirectory() as tmp:
            tricky = 'kit a%sb ${HOME} "q" \'s\' \\;c\rd'
            fl_home = Path(tmp) / tricky / 'home'
            fl_state = Path(tmp) / tricky / 'state'
            cmd, ns = self._run_installed_launch(fl_home, fl_state)
            self.assertIn('--collect', cmd)
            props = [a for a in cmd if a.startswith('--property=ExecStopPost=')]
            self.assertEqual(len(props), 2, cmd)
            cgroup, cleanup = props
            self.assertIn('frostline_tree.py', cleanup)
            self.assertIn('cleanup', cleanup)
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
            probe = subprocess.run(['systemctl', '--user', 'show-environment'], capture_output=True, text=True, timeout=5)
            if probe.returncode == 0:
                dump = Path(tmp) / 'dump.py'
                dump.write_text('import json, sys; open(sys.argv[1], "w").write(json.dumps(sys.argv[2:]))\n')
                rec_out = Path(tmp) / 'argv-out.json'
                want_tool = str(Path(tmp) / 't a%sb ${HOME} "q" \'s\' \\;c\rd.py')
                want_out = str(Path(tmp) / 'o a%sb ${HOME} "q" \'s\' \\;c\rd.json')
                real_prop = ns['cgroup_stop_post_property'](want_tool, want_out)
                # Replace the interpreter invocation with dump.py while keeping the exact quoted tail from launch.py
                prefix = '--property=ExecStopPost=-:/usr/bin/python3 -B -I '
                self.assertTrue(real_prop.startswith(prefix), real_prop)
                tail = real_prop[len(prefix):]
                test_prop = '--property=ExecStopPost=-:/usr/bin/python3 -B -I %s %s %s' % (
                    ns['_systemd_exec_arg'](dump), ns['_systemd_exec_arg'](rec_out), tail)
                unit = 'ios-linux-app-argvtest-%d' % os.getpid()
                r = subprocess.run(['systemd-run', '--user', '--unit=' + unit, '--collect', '--service-type=exec',
                                    test_prop, '/bin/true'], capture_output=True, text=True, timeout=15)
                self.assertEqual(r.returncode, 0, r.stderr)
                import time
                for _ in range(50):
                    if rec_out.exists():
                        break
                    time.sleep(0.05)
                self.assertTrue(rec_out.exists(), 'ExecStopPost did not write argv dump')
                self.assertEqual(json.loads(rec_out.read_text()), [want_tool, '--stop-post', want_out])


RUN_PY = HERE.parents[2] / 'runtime' / 'demoapp-launch' / 'run.py'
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
    """runtime/demoapp-launch/run.py: the cgroup read at stop walks up to the unit, omits raw paths/exception text,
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
