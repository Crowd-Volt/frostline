import argparse
from collections.abc import Callable, Sequence
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

from _scratch import scratch_dir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_flow_shards as shards


class FlowShards(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(scratch_dir(self.addCleanup))

    def test_duration_default_and_count_fallback_keep_pins(self) -> None:
        flows = [shards.Flow(name, name + '.yaml', pin)
                 for name, pin in [('a', None), ('b', 2), ('c', None), ('d', None)]]
        times = {'a': 5, 'b': 3, 'c': 3, 'd': 1}
        mode, assigned = shards.split(flows, 2, 'duration', times)
        self.assertEqual(mode, 'duration')
        self.assertEqual([[f.name for f in group] for group in assigned], [['a', 'd'], ['b', 'c']])
        mode, assigned = shards.split(flows, 2, 'duration', {'a': 5})
        self.assertEqual(mode, 'count')
        self.assertEqual([len(group) for group in assigned], [2, 2])
        self.assertIn(flows[1], assigned[1])
        self.assertCountEqual([flow for group in assigned for flow in group], flows)
        self.assertEqual(shards.split(flows, 2, 'all', {})[1], [[flows[0], flows[2], flows[3]], flows])

    def test_refusal_has_capacity_arithmetic(self) -> None:
        with mock.patch.object(shards, 'capacity', return_value={'admitted': 2, 'arithmetic': '4 CPUs / 2 = 2'}):
            args = shards.parser().parse_args(['--devices', '3', str(self.root), '--app', 'Hello'])
            with self.assertRaisesRegex(shards.ShardError, r'3 devices requested, 2 admitted.*4 CPUs / 2 = 2'):
                shards.run(args, '/fake/cli', '/fake/sudo', shutil.copytree, self.root)

    def test_artifact_import_refuses_path_escape(self) -> None:
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode='w') as archive:
            archive.addfile(tarfile.TarInfo('../outside'), io.BytesIO())
        packed.seek(0)
        folder = self.root / 'results'
        folder.mkdir()
        with self.assertRaisesRegex(shards.ShardError, 'unsafe'):
            shards.import_artifacts(packed, folder)
        self.assertFalse((self.root / 'outside').exists())

    def test_failed_device_preserves_pass_and_retries_pending_flows(self) -> None:
        suite = self.root / 'suite'
        suite.mkdir()
        for name in ('a', 'b', 'c', 'd'):
            (suite / f'{name}.yaml').write_text('appId: test.app\n---\n- assertTrue: true\n')
        out = self.root / 'results'
        args = shards.parser().parse_args(['--devices', '2', str(suite), '--app', 'Hello', '--out', str(out)])

        def fake_flow(device, flow, assignment):
            status = 'infra-failed' if device.index == 1 else 'passed'
            row = shards.record(flow, assignment, device.name, device.sid, status)
            device.flows.append(row)
            return row

        with mock.patch.object(shards.users, 'members', return_value=['fl-shard-1', 'fl-shard-2']), \
                mock.patch.object(shards.Device, 'prepare'), mock.patch.object(shards.Device, 'up'), \
                mock.patch.object(shards.Device, 'flow', fake_flow), mock.patch.object(shards.Device, 'close'), \
                mock.patch.object(shards, 'capacity', return_value={'admitted': 2}):
            summary, rc = shards.run(args, '/fake/cli', '/fake/sudo', shutil.copytree, self.root)
        self.assertEqual(rc, 40)
        self.assertFalse(summary['ok'])
        self.assertEqual(summary['totals'], {'passed': 3, 'failed': 0, 'infra-failed': 1, 'not-run': 0})
        self.assertEqual(len(summary['recovered']), 1)
        for i in (1, 2):
            self.assertTrue((out / f'shard-{i}' / 'summary.json').is_file())
            self.assertTrue((out / f'shard-{i}' / 'junit.xml').is_file())
        merged = ET.parse(out / 'junit.xml').getroot()
        self.assertEqual(len(merged.findall('.//testcase')), 5)
        self.assertEqual(len(merged.findall('.//error')), 1)
        self.assertEqual(len(merged.findall('.//skipped')), 1)
        self.assertEqual(len({(case.get('classname'), case.get('name')) for case in merged.findall('.//testcase')}), 5)
        self.assertEqual(json.loads((out / 'summary.json').read_text())['totals'], summary['totals'])

    def test_unattempted_recovery_moves_to_another_healthy_device(self) -> None:
        suite = self.root / 'suite'
        suite.mkdir()
        for name in 'abcdefg':
            (suite / f'{name}.yaml').write_text('appId: test.app\n---\n- assertTrue: true\n')
        out = self.root / 'results'
        args = shards.parser().parse_args(['--devices', '3', str(suite), '--app', 'Hello', '--out', str(out)])

        def fake_flow(device, flow, assignment):
            status = 'infra-failed' if (device.index, flow.name) in {(1, 'a'), (2, 'd')} else 'passed'
            row = shards.record(flow, assignment, device.name, device.sid, status)
            device.flows.append(row)
            return row

        with mock.patch.object(shards.users, 'members', return_value=['fl-shard-1', 'fl-shard-2', 'fl-shard-3']), \
                mock.patch.object(shards.Device, 'prepare'), mock.patch.object(shards.Device, 'up'), \
                mock.patch.object(shards.Device, 'flow', fake_flow), mock.patch.object(shards.Device, 'close'), \
                mock.patch.object(shards, 'capacity', return_value={'admitted': 3}):
            summary, rc = shards.run(args, '/fake/cli', '/fake/sudo', shutil.copytree, self.root)
        self.assertEqual(rc, 40)
        self.assertIn(('d', 'infra-failed'), [(r['flow'], r['status']) for r in summary['shards'][1]['flows']])
        self.assertIn(('g', 'passed'), [(r['flow'], r['status']) for r in summary['shards'][2]['flows']])
        self.assertNotIn('d', [r['flow'] for r in summary['shards'][2]['flows']])

    def suite(self, names):
        suite = self.root / 'suite'
        suite.mkdir()
        for name in names:
            (suite / f'{name}.yaml').write_text('appId: test.app\n---\n- assertTrue: true\n')
        return suite

    def run_with(self, args, **patches):
        with mock.patch.object(shards.users, 'members', return_value=['fl-shard-1', 'fl-shard-2']), \
                mock.patch.object(shards.Device, 'prepare', lambda device, archive: setattr(device, 'stage', self.root / 'stage')), \
                mock.patch.object(shards.Device, 'close'), \
                mock.patch.object(shards, 'capacity', return_value={'admitted': 2}), \
                mock.patch.multiple(shards.Device, **patches):
            return shards.run(args, '/fake/cli', '/fake/sudo', shutil.copytree, self.root)

    def test_start_failure_recovered_by_the_other_device_keeps_the_exit_code(self) -> None:
        suite = self.suite('abcd')
        args = shards.parser().parse_args(['--devices', '2', str(suite), '--app', 'Hello', '--out', str(self.root / 'o')])

        def up(device):
            if device.index == 1:
                raise shards.ShardError('device start failed (internal)')

        def flow(device, item, assignment):
            row = shards.record(item, assignment, device.name, device.sid, 'failed' if item.name == 'd' else 'passed')
            device.flows.append(row)
            return row

        summary, rc = self.run_with(args, up=up, flow=flow)
        self.assertEqual(rc, 11)   # the one flow that really failed, not 40 for the lost device
        self.assertEqual(summary['totals'], {'passed': 3, 'failed': 1, 'infra-failed': 0, 'not-run': 0})
        self.assertEqual(sorted(r['flow'] for r in summary['recovered']), ['a', 'c'])
        self.assertEqual(summary['shards'][0]['device_errors'], ['device start failed (internal)'])
        merged = ET.parse(self.root / 'o' / 'junit.xml').getroot()
        self.assertEqual((merged.get('errors'), merged.get('failures'), merged.get('skipped')), ('0', '1', '2'))
        self.assertEqual(len(merged.findall('.//testcase')), int(merged.get('tests')))

    def test_unrecovered_start_failure_still_exits_40(self) -> None:
        suite = self.suite('ab')
        args = shards.parser().parse_args(['--devices', '2', str(suite), '--app', 'Hello', '--out', str(self.root / 'o')])

        def up(device):
            raise shards.ShardError('device start failed (launch-failed)')

        summary, rc = self.run_with(args, up=up)
        self.assertEqual(rc, 40)
        self.assertEqual((summary['totals']['infra-failed'], summary['recovered']), (2, []))

    def test_cleanup_failure_is_not_hidden_by_recovery(self) -> None:
        suite = self.suite('ab')
        args = shards.parser().parse_args(['--devices', '2', str(suite), '--app', 'Hello', '--out', str(self.root / 'o')])

        def flow(device, item, assignment):
            row = shards.record(item, assignment, device.name, device.sid, 'passed')
            device.flows.append(row)
            device.errors.append('device cleanup failed')
            return row

        summary, rc = self.run_with(args, up=lambda device: None, flow=flow)
        self.assertEqual((rc, summary['ok']), (40, False))

    def command_script(self, outcomes, relaunch):
        """A fake device command whose flow verdict is keyed by the flow's filename stem.

        Two shard devices run their flows on two threads, so a shared positional queue would let the
        threads decide each other's verdict by scheduling order. Keying on the flow name makes every
        device's answer its own, which is what a real device does."""
        calls = []

        def command(device, operation, args=(), **kwargs):
            calls.append(operation)
            if operation == 'status':
                return {'ok': True, 'session': device.sid, 'state': 'ready', 'supervisor_alive': True}
            if operation == 'relaunch':
                return relaunch()
            if operation == 'flow':
                return {'ok': outcomes[Path(args[0]).stem], 'error': 'flow-failed'}
            return {'ok': True}
        return calls, command

    def test_a_failed_flow_relaunches_the_app_before_the_next_flow(self) -> None:
        suite = self.suite('abc')
        args = shards.parser().parse_args(['--devices', '1', str(suite), '--app', 'Hello', '--out', str(self.root / 'o')])
        calls, command = self.command_script({'a': False, 'b': True, 'c': True}, lambda: {'ok': True})
        with mock.patch.object(shards.Device, 'command', command), \
                mock.patch.object(shards.Device, 'artifacts'):
            summary, rc = self.run_with(args, up=lambda device: None)
        flows = [i for i, call in enumerate(calls) if call == 'flow']
        self.assertEqual([call for call in calls if call in ('flow', 'relaunch')],
                         ['flow', 'relaunch', 'flow', 'flow'])
        self.assertEqual((rc, summary['totals']['failed'], summary['totals']['passed']), (11, 1, 2))
        self.assertEqual(len(flows), 3)

    def test_a_device_that_cannot_reset_stops_and_its_flows_move(self) -> None:
        suite = self.suite('abcd')
        args = shards.parser().parse_args(['--devices', '2', str(suite), '--app', 'Hello', '--out', str(self.root / 'o')])
        calls, command = self.command_script({'a': False, 'b': True, 'c': True, 'd': True},
                                             lambda: {'ok': False, 'error': 'timeout', 'message': 'no\nhome'})
        with mock.patch.object(shards.Device, 'command', command), \
                mock.patch.object(shards.Device, 'artifacts'):
            summary, rc = self.run_with(args, up=lambda device: None)
        # the two shards run in parallel and share the scripted answers, so either one can be the one that fails
        broken = [shard for shard in summary['shards']
                  if any('device reset after a failed flow failed (timeout: no home)' in e for e in shard['device_errors'])]
        self.assertEqual(len(broken), 1)
        self.assertEqual([r['status'] for r in broken[0]['flows']], ['failed', 'not-run'])
        self.assertEqual(rc, 11)
        self.assertEqual(summary['totals']['infra-failed'] + summary['totals']['not-run'], 0)

    def test_start_failure_names_the_command_message(self) -> None:
        device = shards.Device(1, 'fl-shard-1', '/fake/cli', '/fake/sudo', mock.Mock(app='Hello', variant=None, ephemeral=False),
                               'r', self.root, 0)
        reply = {'ok': False, 'error': 'internal', 'message': 'KeyError: x\nsecond line'}
        with mock.patch.object(shards.Device, 'command', return_value=reply):
            with self.assertRaisesRegex(shards.ShardError, r'device start failed \(internal: KeyError: x second line\)'):
                device.up()

    def ready_device(self):
        return shards.Device(1, 'fl-shard-1', '/fake/cli', '/fake/sudo', mock.Mock(), 'r', self.root, 0)

    def test_first_flow_waits_for_the_context_id_and_a_quick_view_tree(self) -> None:
        device = self.ready_device()
        replies = [('status', {'ok': True, 'session': device.sid, 'context': None}),
                   ('status', {'ok': True, 'session': device.sid, 'context': 7}),
                   ('ui-tree', {'ok': False, 'error': 'timeout'}),
                   ('status', {'ok': True, 'session': device.sid, 'context': 7}),
                   ('ui-tree', {'ok': True}), ('status', {'ok': True, 'session': device.sid, 'context': 7}),
                   ('ui-tree', {'ok': True})]
        seen = []

        def command(self_, operation, args=(), **kwargs):
            seen.append(operation)
            want, reply = replies.pop(0)
            self.assertEqual(operation, want)
            return reply

        with mock.patch.object(shards.Device, 'command', command), mock.patch.object(shards.time, 'sleep'):
            device.await_input_ready()
        self.assertEqual(replies, [])
        self.assertGreaterEqual(device.ready_s, 0)

    def test_a_device_that_never_gets_a_context_id_is_a_start_failure(self) -> None:
        device = self.ready_device()
        clock = iter(range(0, 1000, 20))
        with mock.patch.object(shards.Device, 'command', lambda *a, **k: {'ok': True, 'session': device.sid, 'context': None}), \
                mock.patch.object(shards.time, 'sleep'), mock.patch.object(shards.time, 'monotonic', lambda: next(clock)):
            with self.assertRaisesRegex(shards.ShardError, r'not ready for input after 90 s \(no CA context id yet\)'):
                device.await_input_ready()

    def test_flow_heartbeat_tolerates_the_flows_own_relaunch(self) -> None:
        # launchApp with clearState relaunches the app; a heartbeat during that relaunch must not kill the flow.
        device = self.ready_device()
        live = {'ok': True, 'session': device.sid, 'supervisor_alive': True}
        child = mock.MagicMock()
        child.__enter__.return_value = child
        child.communicate.side_effect = [shards.subprocess.TimeoutExpired('flow', 5), (b'{"ok": true}', None)]
        child.returncode = 0
        child.poll.return_value = 0
        with mock.patch.object(shards.subprocess, 'Popen', return_value=child), \
                mock.patch.object(shards.Device, 'command', side_effect=[dict(live, state='relaunching')]) as status:
            self.assertEqual(device.run_flow(['flow'], 60, None), (b'{"ok": true}', 0))
        self.assertEqual(status.call_count, 1)
        for state in ('stopped', 'ended', 'starting'):
            with mock.patch.object(shards.Device, 'command', return_value=dict(live, state=state)):
                with self.assertRaisesRegex(shards.ShardError, 'device became unavailable'):
                    device.check(in_flow=True)
        # between flows the device must be ready again
        with mock.patch.object(shards.Device, 'command', return_value=dict(live, state='relaunching')):
            with self.assertRaisesRegex(shards.ShardError, r'device became unavailable \(relaunching\)'):
                device.check()

    def test_flow_heartbeat_accepts_the_relaunch_pid_gap_only_while_relaunching(self) -> None:
        # `status` reports app_alive false while the old app is gone and the new one has no PID yet.
        device = self.ready_device()
        gap = {'ok': True, 'session': device.sid, 'supervisor_alive': True, 'state': 'relaunching', 'app_alive': False}
        with mock.patch.object(shards.Device, 'command', return_value=dict(gap)):
            device.check(in_flow=True)
        # a dead app in a ready session, a dead supervisor and another session still fail
        for change in ({'state': 'ready'}, {'supervisor_alive': False}, {'session': 'other'}, {'ok': False}):
            with mock.patch.object(shards.Device, 'command', return_value=dict(gap, **change)):
                with self.assertRaisesRegex(shards.ShardError, 'device became unavailable'):
                    device.check(in_flow=True)
        # between flows the PID gap is not a relaunch the flow is making
        with mock.patch.object(shards.Device, 'command', return_value=dict(gap)):
            with self.assertRaisesRegex(shards.ShardError, 'device became unavailable'):
                device.check()

    def test_a_flow_that_never_finishes_relaunching_still_hits_the_host_deadline(self) -> None:
        device = self.ready_device()
        gap = {'ok': True, 'session': device.sid, 'supervisor_alive': True, 'state': 'relaunching', 'app_alive': False}
        child = mock.MagicMock()
        child.__enter__.return_value = child
        child.communicate.side_effect = shards.subprocess.TimeoutExpired('flow', 5)
        child.poll.return_value = None
        clock = iter(range(0, 1000, 6))
        with mock.patch.object(shards.subprocess, 'Popen', return_value=child), \
                mock.patch.object(shards.time, 'monotonic', lambda: next(clock)), \
                mock.patch.object(shards.Device, 'command', return_value=dict(gap)) as status:
            with self.assertRaisesRegex(shards.ShardError, 'host deadline'):
                device.run_flow(['flow'], 20, None)
        self.assertGreaterEqual(status.call_count, 1)
        child.terminate.assert_called()

    def test_lead_first_defaults_on_only_for_a_recently_booted_host(self) -> None:
        def args(*extra: str) -> argparse.Namespace:
            return shards.parser().parse_args(['--devices', '2', str(self.root), '--app', 'Hello', *extra])

        def up(seconds: float | None) -> Callable[[], float | None]:
            return lambda: seconds

        self.assertTrue(shards.lead_first(args(), up(29 * 60)))
        self.assertFalse(shards.lead_first(args(), up(31 * 60)))
        self.assertFalse(shards.lead_first(args(), up(None)))
        self.assertFalse(shards.lead_first(args('--no-lead-first'), up(60)))
        self.assertTrue(shards.lead_first(args('--lead-first'), up(10 * 3600)))
        self.assertIsNone(shards.host_uptime_s(self.root / 'missing'))

    def test_bundle_id_resolves_one_shared_app(self) -> None:
        flows = [shards.Flow('check', 'check.yaml', None, 'test.app')]
        apps = [{'name': 'Private', 'bundle_id': 'test.app', 'shared': False},
                {'name': 'Shared', 'bundle_id': 'test.app', 'shared': True}]
        with mock.patch.object(shards.subprocess, 'run') as call:
            call.return_value = subprocess.CompletedProcess([], 0, json.dumps({'apps': apps}).encode())
            self.assertEqual(shards.resolve_shared_app('/fake/cli', flows, None), 'Shared')
            self.assertEqual(call.call_args.args[0], ['/fake/cli', 'apps', '--json'])
            apps.append(dict(apps[1], name='Another'))
            call.return_value.stdout = json.dumps({'apps': apps}).encode()
            with self.assertRaisesRegex(shards.ShardError, 'one shared match'):
                shards.resolve_shared_app('/fake/cli', flows, None)


class NestedSuites(unittest.TestCase):
    """cv-ci r2: DemoApp keeps its flows in folders (`visual/`, `e2e/`, `_money/`) with a Maestro `config.yaml`; the
    sharder took only top-level files and needed a flattener."""

    def setUp(self) -> None:
        self.root = Path(scratch_dir(self.addCleanup))

    def write(self, rel: str, text: str = 'appId: test.app\n---\n- assertTrue: true\n') -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def names(self, include_tags: str | None = None, exclude_tags: str | None = None) -> list[tuple[str, str]]:
        return [(f.name, f.filename) for f in shards.discover(self.root, None, include_tags, exclude_tags)]

    def test_without_config_only_top_level_files_are_flows(self) -> None:
        self.write('top.yaml')
        self.write('visual/inner.yaml')
        self.assertEqual(self.names(), [('top', 'top.yaml')])

    def test_config_globs_select_nested_flows_and_keep_their_paths(self) -> None:
        self.write('config.yaml', 'flows:\n  - "visual/*"\n  - "e2e/**"\n')
        self.write('top.yaml')
        self.write('visual/dash.yaml')
        self.write('visual/_common/login.yaml', '- tapOn: x\n')   # a helper outside the globs is not a flow
        self.write('e2e/deep/link.yaml')
        self.write('other/skip.yaml')
        self.assertEqual(self.names(), [('link', 'e2e/deep/link.yaml'), ('dash', 'visual/dash.yaml')])

    def test_include_and_exclude_tags_from_config_or_command_line(self) -> None:
        self.write('config.yaml', 'flows: ["**"]\nexcludeTags: [manual]\n')
        self.write('a.yaml', 'appId: test.app\ntags: [smoke]\n---\n- assertTrue: true\n')
        self.write('b/b.yaml', 'appId: test.app\ntags: [manual]\n---\n- assertTrue: true\n')
        self.write('c/c.yaml')
        self.assertEqual([n for n, _ in self.names()], ['a', 'c'])
        self.assertEqual([n for n, _ in self.names(include_tags='smoke,manual', exclude_tags='')], ['a', 'b'])

    def test_shared_stems_are_named_by_path_and_glob_escapes_are_refused(self) -> None:
        self.write('config.yaml', 'flows: ["*/*"]\n')
        self.write('visual/home.yaml')
        self.write('e2e/home.yaml')
        self.write('e2e/only.yaml')
        self.assertEqual(self.names(), [('e2e.home', 'e2e/home.yaml'), ('only', 'e2e/only.yaml'),
                                        ('visual.home', 'visual/home.yaml')])
        self.write('config.yaml', 'flows: ["../*"]\n')
        with self.assertRaisesRegex(shards.ShardError, 'relative globs'):
            shards.discover(self.root)

    def test_nested_flow_runs_from_its_own_folder_in_the_staged_suite(self) -> None:
        self.write('config.yaml', 'flows: ["visual/*"]\n')
        self.write('visual/dash.yaml')
        flow, = shards.discover(self.root)
        device = shards.Device(1, 'fl-shard-1', '/fake/cli', '/fake/sudo',
                               mock.Mock(deadline=60, strict=False, app_id=None), 'r', self.root / 'out', 0)
        device.stage = Path('/var/tmp/frostline-shard.abcdefgh')
        seen = []

        def command(operation: str, args: Sequence[str] = (), **kwargs: object) -> dict[str, object]:
            seen.append((operation, list(args)))
            return {'ok': True, 'session': device.sid, 'state': 'ready', 'supervisor_alive': True}
        with mock.patch.object(device, 'command', side_effect=command), mock.patch.object(device, 'artifacts'):
            row = device.flow(flow, 1)
        self.assertEqual(row['status'], 'passed')
        flow_args = next(args for op, args in seen if op == 'flow')
        # the staged copy is a .maestro folder: `frostline flow FILE` stages from it, so ../ helpers come along
        self.assertEqual(flow_args[0], '/var/tmp/frostline-shard.abcdefgh/.maestro/visual/dash.yaml')


class MatrixDevices(unittest.TestCase):
    """cv-ci r2: K runners with N devices each (--shards K --shard-index I --devices N) split the suite over K x N slots."""
    def setUp(self) -> None:
        self.root = Path(scratch_dir(self.addCleanup))

    def run_matrix(self, extra: list[str]) -> tuple[dict, int, list]:
        suite = self.root / 'suite'
        suite.mkdir()
        for name in 'abcdefgh':
            (suite / f'{name}.yaml').write_text('appId: test.app\n---\n- assertTrue: true\n')
        args = shards.parser().parse_args([str(suite), '--app', 'Hello', '--out', str(self.root / 'out'), *extra])
        seen = []

        def fake_flow(device: shards.Device, flow: shards.Flow, assignment: int) -> dict:
            seen.append((device.prefix[4], device.index, flow.name))
            row = shards.record(flow, assignment, device.name, device.sid, 'passed')
            device.flows.append(row)
            return row
        with mock.patch.object(shards.users, 'members', return_value=['fl-shard-1', 'fl-shard-2']), \
                mock.patch.object(shards.Device, 'prepare'), mock.patch.object(shards.Device, 'up'), \
                mock.patch.object(shards.Device, 'flow', fake_flow), mock.patch.object(shards.Device, 'close'), \
                mock.patch.object(shards, 'capacity', return_value={'admitted': 2}):
            summary, rc = shards.run(args, '/fake/cli', '/fake/sudo', shutil.copytree, self.root)
        return summary, rc, seen

    def test_second_runner_of_two_runs_slots_three_and_four_on_its_own_accounts(self) -> None:
        summary, rc, seen = self.run_matrix(['--shards', '2', '--shard-index', '2', '--devices', '2', '--split', 'count'])
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(summary['assignments']), [1, 2, 3, 4])
        self.assertEqual(sorted({(account, index) for account, index, _ in seen}), [('fl-shard-1', 3), ('fl-shard-2', 4)])
        self.assertEqual(sorted(name for *_, name in seen),
                         sorted(summary['assignments'][3] + summary['assignments'][4]))
        self.assertEqual([s['index'] for s in summary['shards']], [3, 4])

    def test_one_device_per_runner_is_unchanged(self) -> None:
        summary, rc, seen = self.run_matrix(['--shards', '4', '--shard-index', '3', '--split', 'count'])
        self.assertEqual(rc, 0)
        self.assertEqual({(account, index) for account, index, _ in seen}, {('fl-shard-1', 3)})


class TimingHistory(unittest.TestCase):
    def test_a_failed_flow_keeps_its_time_so_the_next_split_stays_by_duration(self) -> None:
        root = Path(scratch_dir(self.addCleanup))
        suite = root / 'suite'
        suite.mkdir()
        for name in 'abc':
            (suite / f'{name}.yaml').write_text('appId: test.app\n---\n- assertTrue: true\n')
        prev = {'shards': [{'flows': [{'flow': 'a', 'status': 'passed', 'wall_s': 90},
                                      {'flow': 'b', 'status': 'failed', 'wall_s': 50},
                                      {'flow': 'c', 'status': 'passed', 'wall_s': 40}]}]}
        (root / 'prev.json').write_text(json.dumps(prev))
        args = shards.parser().parse_args([str(suite), '--devices', '2', '--app', 'Hello', '--dry-run',
                                           '--timings', str(root / 'prev.json')])
        with mock.patch.object(shards, 'capacity', return_value={'admitted': 2}):
            summary, rc = shards.run(args, '/fake/cli', '/fake/sudo', shutil.copytree, root)
        self.assertEqual(summary['split'], 'duration')
        self.assertEqual(summary['assignments'], {1: ['a'], 2: ['b', 'c']})


class DeadlineInRelaunch(unittest.TestCase):
    def test_a_flow_stopped_at_its_deadline_mid_relaunch_is_a_timeout_and_the_device_is_reset(self) -> None:
        root = Path(scratch_dir(self.addCleanup))
        device = shards.Device(1, 'fl-shard-1', '/fake/cli', '/fake/sudo',
                               mock.Mock(deadline=60, strict=False, app_id=None), 'r', root, 0)
        device.stage = Path('/var/tmp/frostline-shard.abcdefgh')
        state = {'s': 'ready'}
        calls = []

        def command(operation: str, args: Sequence[str] = (), **kwargs: object) -> dict[str, object]:
            calls.append(operation)
            if operation == 'flow':
                state['s'] = 'relaunching'
                return {'ok': False, 'error': 'timeout'}
            if operation == 'relaunch':
                state['s'] = 'ready'
                return {'ok': True}
            return {'ok': True, 'session': device.sid, 'state': state['s'], 'supervisor_alive': True, 'app_alive': True}
        with mock.patch.object(device, 'command', side_effect=command), mock.patch.object(device, 'artifacts'):
            row = device.flow(shards.Flow('slow', 'slow.yaml', None), 1)
        self.assertEqual((row['status'], row.get('error')), ('failed', 'timeout'))
        self.assertIn('relaunch', calls)
        self.assertFalse(device.broken)


class Pins(unittest.TestCase):
    def test_pin_by_glob_wins_over_the_header_and_a_typo_is_refused(self) -> None:
        flows = [shards.Flow('buy', 'e2e-money/buy.yaml', None), shards.Flow('home', 'visual/home.yaml', 2)]
        pinned = shards.apply_pins(flows, ['e2e-money/*=1', 'home=3'])
        self.assertEqual([f.pin for f in pinned], [1, 3])
        with self.assertRaisesRegex(shards.ShardError, 'matches no flow: e2e-mony/\\*=1'):
            shards.apply_pins(flows, ['e2e-mony/*=1'])
        with self.assertRaisesRegex(shards.ShardError, 'GLOB=INDEX'):
            shards.apply_pins(flows, ['buy=0'])


class ChildEnv(unittest.TestCase):
    def test_child_switches_follow_sudo_to_the_shard_account(self) -> None:
        env = {'FROSTLINE_CHILD_ENV_FROSTLINE_TREE_MODAL': '1', 'PATH': '/usr/bin', 'FROSTLINE_OTHER': 'x'}
        passed = shards.child_env(env)
        self.assertEqual(passed, ['/usr/bin/env', 'FROSTLINE_CHILD_ENV_FROSTLINE_TREE_MODAL=1'])
        device = shards.Device(1, 'fl-shard-1', '/fake/cli', '/fake/sudo', mock.Mock(), 'r', Path('/x'), 0, passed)
        with mock.patch.object(shards.subprocess, 'run') as call:
            device.run(['/fake/cli', 'status'])
        self.assertEqual(call.call_args.args[0], ['/fake/sudo', '-n', '-H', '-u', 'fl-shard-1', '--', '/usr/bin/env',
                                                  'FROSTLINE_CHILD_ENV_FROSTLINE_TREE_MODAL=1', '/fake/cli', 'status'])
        self.assertEqual(shards.child_env({'PATH': '/usr/bin'}), [])

    def test_a_path_value_is_refused_not_dropped(self) -> None:
        with self.assertRaisesRegex(shards.ShardError, 'short switch value'):
            shards.child_env({'FROSTLINE_CHILD_ENV_DYLD_INSERT_LIBRARIES': '/home/me/x.dylib'})
        with self.assertRaisesRegex(shards.ShardError, 'short switch value'):
            shards.child_env({'FROSTLINE_CHILD_ENV_X': 'a b'})
