"""lab 3 v160: the runner's side of the persistent DeviceHost's private generation channel. A thread stands in for the
device host on the other end of a real SOCK_SEQPACKET pair; the processes are ordinary `sleep` children of this test."""

import importlib.util
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location('device_channel', ROOT / 'runtime/demoapp-launch/device_channel.py')
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


def grandchild():
    """a `sleep` whose parent is a shell started here: its grandparent is this process, as a generation's is the device host
    process the runner started"""
    shell = subprocess.Popen(['sh', '-c', 'sleep 30 & echo $!; wait'], stdout=subprocess.PIPE, text=True)
    return shell, int(shell.stdout.readline())


def alive(pid):
    state = (run._stat_fields(pid) or ['X'])[0]
    return state not in ('Z', 'X')


class DeviceGenerationChannel(unittest.TestCase):
    def setUp(self):
        self.runner, self.host = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(self.runner.close)
        self.addCleanup(self.host.close)
        self.requests = []

    def answer(self, *replies):
        def serve():
            self.requests.append(self.host.recv(65536))
            for reply in replies:
                self.host.send(reply.encode())
        thread = threading.Thread(target=serve)
        thread.start()
        return thread

    def cleanup_process(self, shell, pid):
        def stop():
            try:
                run.os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
            shell.kill()
            shell.wait()
        self.addCleanup(stop)

    def test_request_reply_identity_and_tree(self):
        shell, pid = grandchild()
        self.cleanup_process(shell, pid)
        ticks = run.start_ticks(pid)
        thread = self.answer('S 1 %d %d\n' % (pid, ticks))
        gen = run.DeviceGeneration(self.runner, run.os.getpid(), 1, ['env\tA=1', 'argv\t1\tx'])
        thread.join()
        self.assertEqual(self.requests, [b'gen 1\nenv\tA=1\nargv\t1\tx\n'])
        self.assertEqual((gen.pid, gen.ticks, gen.poll()), (pid, ticks, None))
        self.assertEqual(gen.tree(), [pid])
        gen.kill_tree()
        shell.wait(timeout=5)
        self.host.send(b'E 1 137 0\n')
        self.assertEqual(gen.wait(timeout=5), 137)
        self.assertIsNone(gen.pidfd)

    def test_a_live_process_outside_the_device_is_refused_and_never_signalled(self):
        other = subprocess.Popen(['sleep', '30'])   # parent = this process, so its grandparent is not
        self.addCleanup(lambda: (other.kill(), other.wait()))
        thread = self.answer('S 1 %d %d\n' % (other.pid, run.start_ticks(other.pid)))
        with self.assertRaisesRegex(RuntimeError, 'not the device host'):
            run.DeviceGeneration(self.runner, run.os.getpid(), 1, [])
        thread.join()
        self.assertTrue(alive(other.pid))

    def test_wrong_start_ticks_are_refused(self):
        shell, pid = grandchild()
        self.cleanup_process(shell, pid)
        thread = self.answer('S 1 %d %d\n' % (pid, run.start_ticks(pid) + 1))
        with self.assertRaisesRegex(RuntimeError, 'not the device host'):
            run.DeviceGeneration(self.runner, run.os.getpid(), 1, [])
        thread.join()
        self.assertTrue(alive(pid))

    def test_a_reply_for_another_generation_is_an_error(self):
        thread = self.answer('S 2 1 1\n')
        with self.assertRaisesRegex(RuntimeError, 'answered generation 1'):
            run.DeviceGeneration(self.runner, run.os.getpid(), 1, [])
        thread.join()

    def test_refused_request_and_lost_device_host(self):
        thread = self.answer('E 1 -1 0\n')
        gen = run.DeviceGeneration(self.runner, run.os.getpid(), 1, [])
        thread.join()
        self.assertEqual((gen.pid, gen.poll(), gen.tree()), (None, 255, []))
        shell, pid = grandchild()
        self.cleanup_process(shell, pid)
        thread = self.answer('S 2 %d %d\n' % (pid, run.start_ticks(pid)))
        gen = run.DeviceGeneration(self.runner, run.os.getpid(), 2, [])
        thread.join()
        self.host.close()
        deadline = time.monotonic() + 5
        while gen.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(gen.returncode, 99)

    def test_the_stage_reap_comes_with_the_end(self):
        # SEC-2571 N2: the device host forwards the reap stage one wrote to the pipe only it held; a malformed one is no record
        cases = [
            ('E 1 137 0 reap 4242 4242 9 0\n', {'pid': 4242, 'waited': 4242, 'status': '9', 'killed': 0}),
            ('E 1 137 0 reap 4242 -10 9 1\n', {'pid': 4242, 'waited': -10, 'status': '9', 'killed': 1}),
            ('E 1 0 0\n', None),                                  # stage one wrote none (or an older device host)
            ('E 1 137 0 reap 4242 4242 9\n', None),               # a field short
            ('E 1 137 0 reap 4242 4242 9 2\n', None),             # killed is 0 or 1
            ('E 1 137 0 reap 04242 4242 9 0\n', None),            # no leading zero
            ('E 1 137 0 reap 4242 04242 9 0\n', None),            # in waited either (SEC-2595 F3)
            ('E 1 137 0 reap 4242 4242 G 0\n', None),             # hex
            ('E 1 137 0 reap 4242 4242 9 0 x\n', None),           # nothing after it
            ('E 1 137 1 reap 4242 4242 9 0\n', None),             # not the device host's E shape
        ]
        for message, want in cases:
            with self.subTest(message=message):
                thread = self.answer(message)
                gen = run.DeviceGeneration(self.runner, run.os.getpid(), 1, [])
                thread.join()
                self.assertEqual(gen.stage_reap, want)

    def runner_record(self):
        """run.py's host-record functions, lifted out of run.py with the modules they use"""
        import ast
        import contextlib
        import json
        import re
        import stat
        tree = ast.parse((ROOT / 'runtime/demoapp-launch/run.py').read_text())
        wanted = {'STAGE_REAPS', 'STAGE_REAP_LINE', 'note_generation_app', 'stage_reap_take', 'stage_reap_rows', 'stage_reap_write',
                  'stage_reap_note', 'stage_reap_save'}
        body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted
                or isinstance(n, ast.Assign) and any(getattr(t, 'id', None) in wanted for t in n.targets)]
        ns = {'os': os, 'json': json, 're': re, 'stat': stat, 'contextlib': contextlib}
        exec(compile(ast.Module(body=body, type_ignores=[]), 'run.py', 'exec'), ns)
        control = Path(tempfile.mkdtemp(prefix='fl-ctl-'))
        self.addCleanup(shutil.rmtree, control, True)
        return ns, control

    def reap_pipe(self, data):
        r, w = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
        os.write(w, data)
        os.close(w)
        return r

    def test_the_runner_records_the_reap_beside_the_launch_record(self):
        # run.py's stage_reap_write keeps one row per generation in the host-owned control folder, written once the generation runs an
        # app and completed with the reap at its end; stage_reap_take reads a directly started stage one's pipe once it
        # has ended (the device host's E reply otherwise)
        import json
        import types
        ns, control = self.runner_record()
        r = self.reap_pipe(b'4242 4242 9 0\n')
        ns['stage_reap_write'](control, 3, 11, {'apps': [21], 'stages': [31]})   # running: its pids, no reap yet
        ns['stage_reap_save'](control, 3, types.SimpleNamespace(pid=11, stage_reap_fd=r), {'apps': [21, 22], 'stages': [31]})
        ns['stage_reap_save'](control, 4, types.SimpleNamespace(pid=12, stage_reap={'pid': 5, 'waited': 5, 'status': 'b',
                                                                                     'killed': 0}), {'apps': [23], 'stages': [5]})
        ns['stage_reap_save'](control, 5, types.SimpleNamespace(pid=13, stage_reap=None), {'apps': [24], 'stages': []})   # no row
        rows = json.loads((control / 'stage-reaps.json').read_text())['generations']
        self.assertEqual(rows, [
            {'pid': 4242, 'waited': 4242, 'status': '9', 'killed': 0, 'generation': 3, 'leader': 11, 'apps': [21, 22], 'stages': [31]},
            {'pid': 5, 'waited': 5, 'status': 'b', 'killed': 0, 'generation': 4, 'leader': 12, 'apps': [23], 'stages': [5]}])
        self.assertEqual(os.stat(control / 'stage-reaps.json').st_mode & 0o777, 0o600)
        with self.assertRaises(OSError):
            os.fstat(r)   # read once and closed
        for g in range(6, 80):   # SEC-2595 M18: the newest 64 generations are kept
            ns['stage_reap_write'](control, g, 1, {'apps': [g], 'stages': []})
        rows = json.loads((control / 'stage-reaps.json').read_text())['generations']
        self.assertEqual([row['generation'] for row in rows], list(range(16, 80)))
        (control / 'stage-reaps.json').unlink()
        os.mkfifo(control / 'stage-reaps.json')   # F6: a FIFO in the runner's folder never stops it
        ns['stage_reap_write'](control, 1, 1, {'apps': [1], 'stages': []})
        self.assertEqual(json.loads((control / 'stage-reaps.json').read_text())['generations'][0]['generation'], 1)

    def test_a_running_generation_is_recorded_once_it_runs_an_app(self):
        # SEC-2595 F4, P16: the watch pass writes the generation's row as soon as it notes an app, before the generation ends, so a
        # reader never matches that pid to an older generation's end
        import json
        spec = importlib.util.spec_from_file_location('pid_identity', ROOT / 'runtime/demoapp-launch/pid_identity.py')
        PI = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(PI)
        ns, control = self.runner_record()
        shell, app = grandchild()
        self.cleanup_process(shell, app)
        (control / 'client-pid.txt').write_text(str(app))
        gen = {'apps': [], 'stages': []}
        ns['stage_reap_note'](control, 2, PI, control / 'client-pid.txt', os.getpid(), gen)
        self.assertEqual(json.loads((control / 'stage-reaps.json').read_text())['generations'],
                         [{'generation': 2, 'leader': os.getpid(), 'apps': [app], 'stages': [shell.pid]}])
        os.unlink(control / 'stage-reaps.json')
        ns['stage_reap_note'](control, 2, PI, control / 'client-pid.txt', os.getpid(), gen)   # the same app again: nothing new
        self.assertFalse((control / 'stage-reaps.json').exists())

    def test_only_one_canonical_reap_line_is_a_reap(self):
        # SEC-2595 F3: a process that reaches the pipe before stage one can pad or stuff it; only the one line stage one writes counts
        import types
        ns, _ = self.runner_record()
        for data, want in [
            (b'4242 4242 9 0\n', {'pid': 4242, 'waited': 4242, 'status': '9', 'killed': 0}),
            (b'4242 -10 9 1\n', {'pid': 4242, 'waited': -10, 'status': '9', 'killed': 1}),
            (b'4242 0 0 0\n', {'pid': 4242, 'waited': 0, 'status': '0', 'killed': 0}),
            (b'', None),
            (b'4242 4242 9 0', None),                                   # M22: no newline
            (b' 4242 4242 9 0\n', None),                                # padded
            (b'4242 04242 9 0\n', None),                                # a leading zero
            (b'4242 -0 9 0\n', None),
            (b'4242 4242 9 0\n4242 4242 9 0\n', None),                  # two lines
            (b' ' * 81 + b'4242 4242 9 0\n' + b'4242 4242 9 0\n' * 30, None),   # a stuffed pipe
        ]:
            with self.subTest(data=data[:40]):
                self.assertEqual(ns['stage_reap_take'](types.SimpleNamespace(stage_reap_fd=self.reap_pipe(data))), want)

    def test_a_generation_records_the_apps_and_stages_the_kernel_places(self):
        # SEC-2595 R1, M20, M21: note_generation_app with the real pid_identity: the receipt is read without following a link or
        # blocking on a FIFO, the pid counts only below the generation's leader, and its parent is a stage only below the leader too
        spec = importlib.util.spec_from_file_location('pid_identity', ROOT / 'runtime/demoapp-launch/pid_identity.py')
        PI = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(PI)
        ns, control = self.runner_record()
        note = ns['note_generation_app']
        shell, app = grandchild()
        self.cleanup_process(shell, app)
        receipt = control / 'client-pid.txt'
        gen = {'apps': [], 'stages': []}
        receipt.write_text(str(os.getppid()))   # a process outside the generation
        self.assertEqual((note(PI, receipt, os.getpid(), gen), gen), (False, {'apps': [], 'stages': []}))
        receipt.write_text(str(app))
        self.assertTrue(note(PI, receipt, os.getpid(), gen))
        self.assertEqual(gen, {'apps': [app], 'stages': [shell.pid]})
        self.assertFalse(note(PI, receipt, os.getpid(), gen))   # once
        self.assertTrue(note(PI, receipt, shell.pid, other := {'apps': [], 'stages': []}))
        self.assertEqual(other, {'apps': [app], 'stages': []})   # the app's parent is that leader itself: no stage
        full = {'apps': list(range(2, 66)), 'stages': []}
        self.assertFalse(note(PI, receipt, os.getpid(), full))   # 64 apps at most
        # SEC-2595-delta P5: a parent whose own parent is not the leader is no stage (the app one level deeper)
        deep = subprocess.Popen(['sh', '-c', 'sh -c "sleep 30 & echo \\$!; wait"; true'], stdout=subprocess.PIPE, text=True)
        deep_app = int(deep.stdout.readline())
        self.cleanup_process(deep, deep_app)
        receipt.write_text(str(deep_app))
        self.assertTrue(note(PI, receipt, os.getpid(), deeper := {'apps': [], 'stages': []}))
        self.assertEqual(deeper, {'apps': [deep_app], 'stages': []})
        receipt.unlink()
        receipt.symlink_to(control / 'elsewhere')
        (control / 'elsewhere').write_text(str(app))
        self.assertFalse(note(PI, receipt, shell.pid, {'apps': [], 'stages': []}))   # a link is not the receipt
        receipt.unlink()
        os.mkfifo(receipt)
        began = time.monotonic()
        self.assertFalse(note(PI, receipt, shell.pid, {'apps': [], 'stages': []}))   # a FIFO is not either, and never blocks
        self.assertLess(time.monotonic() - began, 1)

    def test_oversized_request_is_not_sent(self):
        with self.assertRaisesRegex(RuntimeError, 'limit 65535'):
            run.DeviceGeneration(self.runner, run.os.getpid(), 1, ['env\tX=' + 'a' * 70000])


if __name__ == '__main__':
    unittest.main()


class HostHint(unittest.TestCase):
    """#1042 review fix 2: the runner's only write under P/device follows no link the device left there"""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.prefix, self.mine = Path(tmp.name) / 'prefix', Path(tmp.name) / 'mine'
        self.prefix.mkdir()
        self.mine.mkdir()
        (self.mine / 'precious.txt').write_text('keep\n')

    def untouched(self):
        self.assertEqual(sorted(p.name for p in self.mine.iterdir()), ['precious.txt'])
        self.assertEqual((self.mine / 'precious.txt').read_text(), 'keep\n')

    def test_device_folder_symlink_to_a_host_folder(self):
        (self.prefix / 'device').symlink_to(self.mine)
        self.assertEqual(run.write_host_hint(str(self.prefix)), 'written')
        self.untouched()
        self.assertFalse((self.prefix / 'device').is_symlink())
        self.assertEqual((self.prefix / 'device/host.present').read_text(), run.HOST_HINT)

    def test_hint_symlink_into_a_host_folder(self):
        (self.prefix / 'device').mkdir()
        (self.prefix / 'device/host.present').symlink_to(self.mine / 'precious.txt')
        (self.prefix / 'device/gen-1.pid').write_text('1\n')   # old files stay: nothing reads them, nothing clears them
        self.assertEqual(run.write_host_hint(str(self.prefix)), 'written')
        self.untouched()
        self.assertFalse((self.prefix / 'device/host.present').is_symlink())
        self.assertTrue((self.prefix / 'device/gen-1.pid').exists())

    def test_a_hint_directory_is_refused_without_harm(self):
        (self.prefix / 'device/host.present').mkdir(parents=True)
        self.assertTrue(run.write_host_hint(str(self.prefix)).startswith('refused: hint file'))
        self.untouched()

    def test_fresh_prefix(self):
        self.assertEqual(run.write_host_hint(str(self.prefix)), 'written')
        self.assertEqual(os.stat(self.prefix / 'device').st_mode & 0o777, 0o755 & ~self.umask())

    @staticmethod
    def umask():
        m = os.umask(0)
        os.umask(m)
        return m
