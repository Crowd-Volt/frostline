"""lab 3 v160: the runner's side of the persistent DeviceHost's private generation channel. A thread stands in for the
device host on the other end of a real SOCK_SEQPACKET pair; the processes are ordinary `sleep` children of this test."""

import importlib.util
import os
from pathlib import Path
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
