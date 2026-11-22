"""lab 3 v163: a device-written PID receipt (frames/client-pid.txt) reaches a process only when the kernel places it and its
parent below the root the runner started; the signal goes through a pidfd. Real processes: a shell stands in for the launch
root, a second shell for DisplayHost's stage two, a sleep for the app; a decoy sleep runs outside the root."""

import ast
import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location('pid_identity', ROOT / 'runtime/demoapp-launch/pid_identity.py')
PI = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PI)


def alive(pid):
    f = PI.stat_fields(pid)
    return f is not None and f[0] not in ('Z', 'X')


def wait_gone(pid, timeout=5):
    deadline = time.monotonic() + timeout
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    return not alive(pid)


class PidReceipts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.receipt = Path(tmp.name) / 'client-pid.txt'
        # root (sh) -> stage (sh) -> app (sleep); the root prints the stage's and the app's PIDs
        self.root = subprocess.Popen(['sh', '-c', 'sh -c \'sleep 30 & echo $$ $!; wait\' & wait'],
                                     stdout=subprocess.PIPE, text=True, start_new_session=True)
        self.addCleanup(self.stop, self.root)
        self.stage, self.app = map(int, self.root.stdout.readline().split())
        self.decoy = subprocess.Popen(['sleep', '30'])
        self.addCleanup(self.stop, self.decoy)

    @staticmethod
    def stop(p):
        try:
            os.killpg(p.pid, signal.SIGKILL) if p.args[0] == 'sh' else p.kill()
        except OSError:
            pass
        p.wait()

    def write(self, pid):
        self.receipt.write_text('%d\n' % pid)

    def test_the_app_below_the_root_is_signalled(self):
        self.write(self.app)
        self.assertEqual(PI.kill_receipt(self.receipt, self.root.pid), (self.app, None))
        self.assertTrue(wait_gone(self.app))

    def test_a_process_outside_the_root_is_refused_and_survives(self):
        # the device names a process the runner's user can signal; its real parent (this test) is not below the root
        self.write(self.decoy.pid)
        pid, why = PI.kill_receipt(self.receipt, self.root.pid)
        self.assertIsNone(pid)
        self.assertIn('not below this launch', why)
        time.sleep(0.1)
        self.assertIsNone(self.decoy.poll())

    def test_the_root_itself_is_refused(self):
        self.write(self.root.pid)
        self.assertEqual(PI.kill_receipt(self.receipt, self.root.pid)[0], None)
        self.assertIsNone(self.root.poll())

    def test_dead_or_garbage_receipts_are_refused(self):
        for text in ('', 'x', '0', '1', '-5', '99999999'):
            self.receipt.write_text(text)
            self.assertIsNone(PI.kill_receipt(self.receipt, self.root.pid)[0], text)
        self.assertIsNone(self.decoy.poll())

    def test_a_root_that_ended_has_no_tree(self):
        other = subprocess.Popen(['true'])
        other.wait()
        self.write(self.app)
        self.assertIsNone(PI.kill_receipt(self.receipt, other.pid)[0])
        self.assertTrue(alive(self.app))

    def test_maps_only_for_a_process_below_the_root(self):
        self.write(self.decoy.pid)
        pid, why = PI.read_proc_file(self.receipt, self.root.pid, 'maps')
        self.assertIsNone(pid)
        self.assertIn('not below this launch', why)
        self.write(self.app)
        pid, maps = PI.read_proc_file(self.receipt, self.root.pid, 'maps')
        self.assertEqual(pid, self.app)
        for _ in range(100):   # the app is `sh -c ... sleep`: until its exec lands, its maps are the shell's
            if 'sleep' in maps:
                break
            time.sleep(0.05)
            pid, maps = PI.read_proc_file(self.receipt, self.root.pid, 'maps')
        self.assertIn('sleep', maps)

    def test_the_stage_receipt_is_not_an_input(self):
        # run.py's kill path reads only the app receipt and decides by the kernel tree
        src = (ROOT / 'runtime/demoapp-launch/run.py').read_text()
        fn = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef) and n.name == 'relaunch_kill_app')
        body = '\n'.join(ast.get_source_segment(src, n) for n in fn.body[1:])   # the code, not the docstring
        self.assertNotIn('provider-stage-pid', body)
        self.assertNotIn('os.kill', body)
        self.assertIn('kill_receipt', body)


if __name__ == '__main__':
    unittest.main()
