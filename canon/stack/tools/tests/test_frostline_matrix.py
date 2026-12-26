"""Exercise the matrix against a public wrapper without a kit or simulator."""
import json
import os
from pathlib import Path
import re
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from PIL import Image

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_matrix as matrix  # noqa: E402

# How long one run of the matrix over the fake may take before it counts as hung. A guard, not a budget: eight cells are some fifty
# Python processes, which took over 15 s on a loaded check box (11-30, 12-01).
HANG_GUARD_S = 180


FAKE = r'''
import fcntl
import json
import os
from pathlib import Path
import signal
import sys
import time

assert not any(key.startswith('FROSTLINE_') for key in os.environ)
root = Path(os.environ['MATRIX_FAKE_ROOT'])
mode = os.environ.get('MATRIX_FAKE_MODE')
if sys.argv[1:] == ['help', 'up', '--json']:
    with (root / 'help-calls').open('a') as log:
        log.write('up\n')
    flags = ['--app']
    if mode in ('device-type', 'overlap'):
        flags.append('--device-type')
    print(json.dumps({'ok': True, 'verbs': [{'name': 'up', 'args': [{'flags': [flag]} for flag in flags]}]}))
    raise SystemExit(0)

assert sys.argv[1:3] == ['--json', '--device'], sys.argv
device, verb, *args = sys.argv[3:]
active = root / device

with (root / 'events').open('a+') as log:
    fcntl.flock(log, fcntl.LOCK_EX)
    if verb == 'up' and mode != 'sudo':
        active.write_text(args[args.index('--app') + 1])
    if verb == 'down' and mode != 'bad-down':
        active.unlink(missing_ok=True)
    log.write(json.dumps([device, verb, args, len(list(root.glob('m[0-9a-f]*')))]) + '\n')
    log.flush()

if mode == 'sudo':
    print('sudo: The "no new privileges" flag is set', file=sys.stderr)
    raise SystemExit(1)

if verb == 'up':
    if '--device-type' in args:
        assert mode in ('device-type', 'overlap') and (root / 'help-calls').is_file()
    if mode == 'bad-up':
        print('invalid JSON')
        raise SystemExit(1)
    print(json.dumps({'ok': True, 'session': device, 'run': '/private/run'}))
elif verb == 'wait':
    assert args[:2] == ['--for', 'ready']
    assert active.exists()
    if mode == 'overlap':
        # hold this device until a second one is up beside it. A parallel run meets here once and no wait is held after that; a serial
        # run never does, and says so once (a short window per wait both missed a slow second worker and cost a serial run all eight).
        met, alone = root / 'overlapped', root / 'ran-alone'
        deadline = time.monotonic() + 15
        while not met.exists() and not alone.exists():
            if len(list(root.glob('m[0-9a-f]*'))) >= 2:
                met.touch()
            elif time.monotonic() >= deadline:
                alone.touch()
            else:
                time.sleep(0.01)
elif verb == 'test' and args[:1] == ['flow']:
    assert active.exists()
    if mode == 'hang':
        if os.fork() == 0:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            (root / 'grandchild').write_text(str(os.getpid()))
            time.sleep(10)
            os._exit(0)
        time.sleep(10)
    if mode == 'bad-flow':
        print(json.dumps({'event': 'assertion'}))
        print(json.dumps({'ok': False, 'error': 'expectation', 'message': '<tag> | wrong label'}))
        raise SystemExit(16)
elif verb == 'look' and args[:1] == ['--out']:
    assert active.exists()
    if mode != 'missing-shot':
        from PIL import Image
        base = Path(active.read_text()).stem == 'Base'
        size = (8, 9) if base and mode == 'resize' else (9, 9)
        image = Image.new('RGB', size)
        if not base:
            image.putpixel((0, 0), (255, 255, 255))
        image.save(args[1])
elif verb == 'down':
    assert args[:2] == ['--wait', '--timeout']
    if mode == 'bad-down':
        print(json.dumps({'ok': False, 'error': 'busy'}))
        raise SystemExit(1)
elif verb == 'state':
    assert args == ['clear', '--all'] and not active.exists()
else:
    raise AssertionError(sys.argv)

print(json.dumps({'ok': True}))
'''

class Matrix(unittest.TestCase):
    def setUp(self):
        prior = os.umask(0o002)
        self.addCleanup(os.umask, prior)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.kit = self.root / 'kit'
        self.libexec = self.kit / 'libexec/frostline'
        self.libexec.mkdir(parents=True)
        self.fake = self.script('frostline', f'#!{sys.executable}\n' + FAKE)
        self.extension = self.script('frostline-matrix', (TOOLS / 'frostline_matrix.py').read_text())
        self.app = self.root / 'Head with spaces.app'
        self.app.mkdir()
        self.base = self.root / 'Base.app'
        self.base.mkdir()
        self.flow = self.root / 'Steps with spaces.yaml'
        self.flow.touch()
        self.run_number = 0

    def script(self, name, source):
        file = (self.libexec if name == 'frostline-matrix' else self.bin) / name
        file.write_text(source)
        file.chmod(0o755)
        return file

    def test_help_names_the_direct_kit_path_once(self) -> None:
        result = subprocess.run([self.extension, '--help'], capture_output=True, text=True, timeout=HANG_GUARD_S)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'usage: {shlex.quote(str(self.extension))}', result.stdout)
        self.assertEqual(result.stdout.count(str(self.extension)), 1)

    def command(self, flags, *, mode=''):
        self.run_number += 1
        fake_root = self.root / f'fake-{self.run_number}'
        fake_root.mkdir()
        out = self.root / f'out-{self.run_number}'
        argv = [str(self.extension), '--json']
        env = {'PATH': f'{self.bin}:/usr/bin', 'HOME': str(self.root), 'USER': 'matrix-fixture',
               'FROSTLINE_HOME': str(self.kit), 'FROSTLINE_STATE': '/private/state',
               'FROSTLINE_SERVICE_USER': 'matrix-service', 'FROSTLINE_BIN': str(self.fake),
               'FROSTLINE_WRAPPER': str(self.fake), 'MATRIX_FAKE_ROOT': str(fake_root),
               'MATRIX_FAKE_MODE': mode}
        return argv + ['--app', str(self.app), '--out', str(out), *flags], env, fake_root, out

    def run_matrix(self, *flags, mode=''):
        argv, env, fake_root, out = self.command(flags, mode=mode)
        result = subprocess.run(argv, cwd=TOOLS, env=env, capture_output=True, text=True, timeout=HANG_GUARD_S)
        if result.returncode not in (0, 1):
            self.fail(f'matrix exited {result.returncode}: {result.stderr}')
        receipt = json.loads((out / 'matrix.json').read_text())
        summary = json.loads(result.stdout)
        self.assertEqual((summary['ok'], summary['out']), (receipt['ok'], str(out)))
        return result, receipt, fake_root, out

    @staticmethod
    def events(fake_root):
        return [json.loads(row) for row in (fake_root / 'events').read_text().splitlines()]

    def assert_parallel(self, events):
        up = [row for row in events if row[1] == 'up']
        self.assertEqual(len(up), 8)
        self.assertEqual(len({row[0] for row in up}), 8)
        self.assertEqual(max(row[3] for row in events), 2)

    def assert_snapshot(self, events):
        self.assertTrue(all('--from' in row[2] and row[2][row[2].index('--from') + 1] == 'logged-in'
                            and '--ephemeral' not in row[2] for row in events if row[1] == 'up'))

    def assert_down(self, fake_root):
        events = self.events(fake_root)
        self.assertCountEqual([row[0] for row in events if row[1] == 'up'],
                              [row[0] for row in events if row[1] == 'down'])
        self.assertEqual(list(fake_root.glob('m[0-9a-f]*')), [])

    def assert_grandchild_exited(self, fake_root):
        pid = int((fake_root / 'grandchild').read_text())
        try:
            fd = os.pidfd_open(pid)
        except ProcessLookupError:
            return
        try:
            poller = select.poll()
            poller.register(fd, select.POLLIN)
            if not poller.poll(1000):
                signal.pidfd_send_signal(fd, signal.SIGKILL)
                self.fail('Frostline grandchild survived process-group teardown')
        finally:
            os.close(fd)

    def test_non_default_sizes_require_device_type_before_any_launch(self):
        for flags in (('--sizes', 'iPhone-17,iPhone-16'), ('--preset', 'full')):
            with self.subTest(flags=flags):
                argv, env, fake_root, out = self.command(flags)
                result = subprocess.run(argv, cwd=TOOLS, env=env, capture_output=True, text=True, timeout=HANG_GUARD_S)
                self.assertEqual(result.returncode, 2)
                self.assertIn('does not support --device-type', result.stderr)
                self.assertEqual((fake_root / 'help-calls').read_text(), 'up\n')
                self.assertFalse((fake_root / 'events').exists())
                self.assertFalse(out.exists())

    def test_explicit_sizes_launch_all_supported_profiles(self):
        sizes = ('iPhone-16', 'iPhone-17', 'iPhone-Air', 'iPhone-16-Plus', 'iPhone-17-Pro-Max', 'iPad-A16')
        result, receipt, fake_root, _ = self.run_matrix(
            '--sizes', ','.join(sizes), '--appearances', 'light', mode='device-type')
        self.assertEqual(result.returncode, 0)
        self.assertEqual((fake_root / 'help-calls').read_text(), 'up\n')
        launches = [row[2] for row in self.events(fake_root) if row[1] == 'up']
        self.assertEqual([cell['config']['size'] for cell in receipt['cells']], list(sizes))
        self.assertEqual([args[args.index('--device-type') + 1] if '--device-type' in args else None
                          for args in launches],
                         ['iphone-16', None, 'iphone-air', 'iphone-16-plus', 'iphone-17-pro-max', 'ipad-a16'])

    def test_default_launch_args_work_with_real_up_parser(self):
        result, _, fake_root, _ = self.run_matrix('--preset', 'compact')
        self.assertEqual(result.returncode, 0)
        self.assertFalse((fake_root / 'help-calls').exists())
        launches = [row[2] for row in self.events(fake_root) if row[1] == 'up']
        self.assertEqual(len(launches), 2)
        env = dict(os.environ, FROSTLINE_HOME=str(self.root), FROSTLINE_STATE=str(self.root))
        for args in launches:
            self.assertNotIn('--device-type', args)
            result = subprocess.run(
                [sys.executable, '-B', '-c', 'import sys, frostline_core; frostline_core.parser().parse_args(sys.argv[1:])',
                 'up', *args], cwd=TOOLS, env=env, capture_output=True, text=True, timeout=HANG_GUARD_S)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_parallel_bounds(self):
        for parallel in ('0', '17'):
            with self.subTest(parallel=parallel):
                argv, env, fake_root, out = self.command(['--parallel', parallel])
                result = subprocess.run(argv, cwd=TOOLS, env=env, capture_output=True, text=True, timeout=HANG_GUARD_S)
                self.assertEqual(result.returncode, 2)
                self.assertIn('--parallel must be between 1 and 16', result.stderr)
                self.assertFalse((fake_root / 'events').exists())
                self.assertFalse(out.exists())
        result, _, _, _ = self.run_matrix('--parallel', '16', '--appearances', 'light')
        self.assertEqual(result.returncode, 0)

    def test_internal_matrix_runs_through_public_cli(self):
        result, receipt, fake_root, out = self.run_matrix(
            '--flow', str(self.flow), '--from', 'logged-in', '--parallel', '2',
            '--sizes', 'iPhone-17-Pro-Max,iPhone-17', '--dynamic-type', 'AX3', '--locales', 'en_US,ar_SA',
            mode='overlap')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(receipt['passed'], 8)
        events = self.events(fake_root)
        self.assert_parallel(events)
        self.assert_snapshot(events)
        self.assert_down(fake_root)
        first = receipt['cells'][0]
        self.assertEqual(list(first['config'].values()), ['iPhone-17-Pro-Max', 'light', 'AX3', 'en_US'])
        device = first['builds']['head']['device']
        calls = {row[1]: row[2] for row in events if row[0] == device}
        self.assertIn('iphone-17-pro-max', calls['up'])
        self.assertIn('--app-arg=-UIPreferredContentSizeCategoryName', calls['up'])
        self.assertIn('--app-arg=UICTContentSizeCategoryAccessibilityXL', calls['up'])
        self.assertEqual(calls['test'], ['flow', str(self.flow)])
        self.assertEqual(len([row for row in events if row[1] == 'state']), 8)
        arabic = next(row for row in events if row[1] == 'up' and 'ar_SA' in row[2])
        self.assertIn('ar-SA', arabic[2])
        self.assertNotIn('/private/run', (out / 'matrix.json').read_text())
        self.assertEqual(out.stat().st_mode & 0o777, 0o700)
        self.assertEqual((out / 'sheet.html').read_text().count('data:image/png;base64,'), 8)

    def test_comparison_and_offline_reports(self):
        result, receipt, fake_root, out = self.run_matrix(
            '--base-app', str(self.base), '--flow', str(self.flow), '--appearances', 'dark',
            '--from', 'logged-in')
        self.assertEqual(result.returncode, 0)
        cell = receipt['cells'][0]
        self.assertEqual(cell['diff']['changed_pixels'], 1)
        self.assertAlmostEqual(cell['diff']['changed_fraction'], 1 / 81, places=6)
        self.assertLess(cell['diff']['ssim'], 1)
        self.assertEqual(cell['diff']['size_delta'], [0, 0])
        self.assertEqual(set(cell['builds']), {'base', 'head'})
        events = self.events(fake_root)
        self.assertEqual([row[2] for row in events if row[1] == 'test'], [['flow', str(self.flow)]] * 2)
        self.assertEqual([row[3] for row in events if row[1] == 'up'], [1, 1])
        self.assert_snapshot(events)
        self.assert_down(fake_root)
        with Image.open(out / cell['diff']['screenshot']) as image:
            self.assertEqual(image.getpixel((0, 0)), (255, 40, 40))
        html = (out / 'sheet.html').read_text()
        self.assertEqual(len(re.findall(r'<img .*?data:image/png;base64,', html)), 3)
        self.assertNotRegex(html, r'https?://|border:\s*1px')
        self.assertIn('1 changed pixel', html)
        md = (out / 'sheet.md').read_text()
        self.assertIn('| iPhone-17 | dark | default | en_US | Passed |', md)
        self.assertIn('[Diff](cell-001-diff.png)', md)

    def test_reports_dimension_change_without_resizing(self):
        _, receipt, _, _ = self.run_matrix('--base-app', str(self.base), '--appearances', 'light', mode='resize')
        diff = receipt['cells'][0]['diff']
        self.assertFalse(diff['comparable'])
        self.assertEqual(diff['base_size'], [8, 9])
        self.assertEqual(diff['size_delta'], [1, 0])
        self.assertIsNone(diff['changed_pixels'])
        self.assertIsNone(diff['ssim'])

    def test_failure_remains_local_and_captures_evidence(self):
        result, receipt, fake_root, out = self.run_matrix('--flow', str(self.flow), mode='bad-flow')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(receipt['passed'], 0)
        for cell in receipt['cells']:
            build = cell['builds']['head']
            self.assertEqual(build['steps']['flow']['error'], 'expectation')
            self.assertTrue((out / build['screenshot']).is_file())
        self.assert_down(fake_root)
        self.assertIn('&lt;tag&gt; | wrong label', (out / 'sheet.html').read_text())
        self.assertIn('&lt;tag&gt; &#124; wrong label', (out / 'sheet.md').read_text())

    def test_bad_launch_receipt_and_missing_screenshot(self):
        for mode, step, expected in (('bad-up', 'up', 'tool-failed'),
                                     ('missing-shot', 'screenshot', 'gone')):
            with self.subTest(mode=mode):
                result, receipt, fake_root, _ = self.run_matrix('--appearances', 'light', mode=mode)
                self.assertEqual(result.returncode, 1)
                build = receipt['cells'][0]['builds']['head']
                self.assertEqual(build['steps'][step]['error'], expected)
                self.assert_down(fake_root)

    def test_sudo_block_is_visible(self):
        result, receipt, fake_root, _ = self.run_matrix('--appearances', 'light', mode='sudo')
        self.assertEqual(result.returncode, 1)
        launch = receipt['cells'][0]['builds']['head']['steps']['up']
        self.assertEqual(launch['error'], 'permission')
        self.assertTrue(launch['service_unavailable'])
        self.assertEqual([row[1] for row in self.events(fake_root)], ['up'])

    def test_failed_teardown_prevents_new_work(self):
        result, receipt, fake_root, _ = self.run_matrix(mode='bad-down')
        self.assertEqual(result.returncode, 1)
        self.assertFalse(receipt['cells'][0]['builds']['head']['cleanup_ok'])
        self.assertTrue(receipt['cells'][1]['cancelled'])
        self.assertEqual(len([row for row in self.events(fake_root) if row[1] == 'up']), 1)

    def test_timeout_stops_devices(self):
        result, receipt, fake_root, _ = self.run_matrix(
            # the step that hangs must have started its grandchild before the step's time is up: the fake's interpreter did
            # not get there within 2 s on a loaded box (12-04)
            '--flow', str(self.flow), '--timeout', '10', '--appearances', 'light', mode='hang')
        self.assert_grandchild_exited(fake_root)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(receipt['cells'][0]['builds']['head']['steps']['flow']['error'], 'timeout')
        self.assert_down(fake_root)

    def test_interrupt_stops_devices_and_writes_partial_report(self):
        argv, env, fake_root, out = self.command(['--flow', str(self.flow)], mode='hang')
        with subprocess.Popen(argv, cwd=TOOLS, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                ready = fake_root / 'grandchild'
                # the matrix's start (its Python, the fake device, the flow and its grandchild) is not what this tests: 60 s bounds a
                # hang only. It took 8.7 s at 3 % of a CPU, past the 5 s this waited before (12-10); the interrupt below kept its 5 s.
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    if ready.exists():
                        break
                    time.sleep(0.01)
                else:
                    self.fail('flow did not start a grandchild')
                process.send_signal(signal.SIGINT)
                stdout, stderr = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 130, stderr)
            finally:
                if process.poll() is None:
                    process.kill()
        self.assert_grandchild_exited(fake_root)
        self.assertTrue(json.loads(stdout)['interrupted'])
        receipt = json.loads((out / 'matrix.json').read_text())
        self.assertTrue(all(cell['cancelled'] for cell in receipt['cells']))
        self.assert_down(fake_root)

    def test_presets_and_explicit_axis_overrides(self):
        args = matrix.parser().parse_args(['--app', 'App.app', '--preset', 'full'])
        self.assertEqual(matrix.matrix_axes(args),
                         (('iPhone-16', 'iPhone-17', 'iPhone-17-Pro-Max'), ('light', 'dark'),
                          ('default', 'AX3'), ('en_US', 'ar_SA')))
        args.locales = 'ar_SA,ar_SA'
        self.assertEqual(matrix.matrix_axes(args)[-1], ('ar_SA',))
        args.sizes = 'iPhone-SE'
        with self.assertRaises(ValueError):
            matrix.matrix_axes(args)
        args = matrix.parser().parse_args(['--app', 'App.app'])
        self.assertEqual(matrix.matrix_axes(args), (('iPhone-17',), ('light', 'dark'), ('default',), ('en_US',)))

    def test_planted_regressions_are_caught(self):
        original = (TOOLS / 'frostline_matrix.py').read_text()
        variants = (
            ("options += ['--from', args.snapshot]", "options += ['--ephemeral']",
             lambda fake_root: self.assert_snapshot(self.events(fake_root))),
            ('max_workers=min(args.parallel, len(configs))', 'max_workers=1',
             lambda fake_root: self.assert_parallel(self.events(fake_root))),
            ("steps['down'] = down = cli.call(device, command, CLEANUP_TIMEOUT + 2, cleanup=True)",
             "steps['down'] = down = {'ok': True}", self.assert_down),
        )
        for before, after, check in variants:
            with self.subTest(before=before):
                self.assertEqual(original.count(before), 1)
                self.script('frostline-matrix', original.replace(before, after))
                _, _, fake_root, _ = self.run_matrix(
                    '--from', 'logged-in', '--parallel', '2', '--sizes', 'iPhone-17,iPhone-17-Pro-Max',
                    '--locales', 'en_US,ar_SA', mode='overlap')
                with self.assertRaises(AssertionError):
                    check(fake_root)


if __name__ == '__main__':
    unittest.main()
