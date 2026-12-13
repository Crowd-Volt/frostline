"""lab 3 v161 (#1023 review A): a launch marked guest_child_policy required fails unless the generation's DisplayHost logged
that it kept the nested ruleset and one of its images holds a Landlock ruleset descriptor. Real processes: a shell stands in
for the generation leader, a Python child for the serving DisplayHost image (it holds a real ruleset, or none), a sleep for
the app."""

import importlib.util
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location('guest_policy', ROOT / 'runtime/arm-cpu-query/guest_policy.py')
GP = importlib.util.module_from_spec(spec)
spec.loader.exec_module(GP)

HOLDER = r'''
import importlib.util, sys, time
spec = importlib.util.spec_from_file_location('gp', sys.argv[1]); gp = importlib.util.module_from_spec(spec); spec.loader.exec_module(gp)
fd = gp.guest_ruleset([sys.argv[2]]) if sys.argv[3] == 'hold' else None
import subprocess
if sys.argv[4] == 'guest-holds':   # the app (a guest) creates and holds its own ruleset; the serving image holds none
    app = subprocess.Popen([sys.executable, '-c', GUEST, sys.argv[1], sys.argv[2]], stdout=subprocess.PIPE, text=True)
    guest_fd = int(app.stdout.readline())
else:
    app, guest_fd = subprocess.Popen(['sleep', '30']), -1
print(app.pid, fd if fd is not None else -1, guest_fd, flush=True)
time.sleep(30)
'''.replace('GUEST', repr(r'''
import importlib.util, sys, time
spec = importlib.util.spec_from_file_location('gp', sys.argv[1]); gp = importlib.util.module_from_spec(spec); spec.loader.exec_module(gp)
print(gp.guest_ruleset([sys.argv[2]]), flush=True)
time.sleep(30)
'''))


def landlock_available():
    try:
        with tempfile.TemporaryDirectory() as d:
            os.close(GP.guest_ruleset([d]))
        return True
    except OSError:
        return False


@unittest.skipUnless(platform.system() == 'Linux' and landlock_available(), 'needs Linux with Landlock')
class DisplayPolicyHeld(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.log = self.dir / 'stderr.log'
        self.log.write_bytes(b'frostline-relaunch generation=2\n')
        self.offset = self.log.stat().st_size

    def generation(self, mode, guest='plain'):
        """leader (sh) -> serving image (python, with or without a ruleset descriptor) -> app (sleep, or a python guest
        holding its own ruleset). Sets self.fd and self.guest_fd to the descriptor numbers they hold (-1: none)."""
        leader = subprocess.Popen(['sh', '-c', '"$@"; wait', 'sh', sys.executable, '-c', HOLDER,
                                   str(ROOT / 'runtime/arm-cpu-query/guest_policy.py'), str(self.dir), mode, guest],
                                  stdout=subprocess.PIPE, text=True, start_new_session=True)
        app, self.fd, self.guest_fd = map(int, leader.stdout.readline().split())
        self.addCleanup(lambda: (os.killpg(leader.pid, 9), leader.wait()))
        pid_file = self.dir / 'client-pid.txt'
        pid_file.write_text('%d\n' % app)
        deadline = time.monotonic() + 5
        while not GP.app_below(self.dir, pid_file, leader.pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        return leader, pid_file

    def test_kept_and_held_passes(self):
        leader, pid_file = self.generation('hold')
        self.assertTrue(GP.app_below(self.dir, pid_file, leader.pid))
        with self.log.open('ab') as f:
            f.write(b'linux-display guest-policy retained fd=%d mono_us=1\n' % self.fd)
        got = GP.display_policy_held(self.dir, self.log, self.offset, leader.pid)
        self.assertTrue(got['ok'], got)
        self.assertEqual(got['holder'], int(GP.children(leader.pid)[0]))

    def test_a_guest_holding_its_own_ruleset_does_not_count(self):
        # #1042 review fix 3: a guest (below the serving image) can create a ruleset without privilege; the line names its fd
        leader, _ = self.generation('none', 'guest-holds')
        self.assertGreaterEqual(self.guest_fd, 3)
        with self.log.open('ab') as f:
            f.write(b'linux-display guest-policy retained fd=%d\n' % self.guest_fd)
        for depth in (0, 1):
            got = GP.display_policy_held(self.dir, self.log, self.offset, leader.pid, depth)
            self.assertEqual((got['ok'], got['holder']), (False, None), (depth, got))

    def test_the_line_must_name_the_held_descriptor(self):
        # #1042 review fix 3: the serving image holds a ruleset, but the (device-writable) line names another descriptor
        leader, _ = self.generation('hold')
        with self.log.open('ab') as f:
            f.write(b'linux-display guest-policy retained fd=%d\n' % (self.fd + 7))
        got = GP.display_policy_held(self.dir, self.log, self.offset, leader.pid)
        self.assertFalse(got['ok'], got)
        self.assertIn('at the logged descriptor', got['why'])

    def test_single_image_mode_checks_the_leader_only(self):
        # depth 0: the leader is the serving image; its child's ruleset does not count
        leader, _ = self.generation('hold')
        with self.log.open('ab') as f:
            f.write(b'linux-display guest-policy retained fd=%d\n' % self.fd)
        self.assertFalse(GP.display_policy_held(self.dir, self.log, self.offset, leader.pid, 0)['ok'])

    def test_lost_keys_fail_the_launch(self):
        # both keys lost on the way: DisplayHost neither logs nor holds a ruleset (the legacy unconfined clone)
        leader, _ = self.generation('none')
        got = GP.display_policy_held(self.dir, self.log, self.offset, leader.pid)
        self.assertEqual((got['ok'], got['logged'], got['holder']), (False, False, None))
        self.assertIn('did not log', got['why'])

    def test_a_line_alone_is_not_enough(self):
        # the log is in a device-writable folder: a written line without a held descriptor still fails
        leader, _ = self.generation('none')
        with self.log.open('ab') as f:
            f.write(b'linux-display guest-policy retained fd=9\n')
        got = GP.display_policy_held(self.dir, self.log, self.offset, leader.pid)
        self.assertFalse(got['ok'])
        self.assertIn('does not hold a Landlock ruleset', got['why'])

    def test_an_earlier_generation_line_does_not_count(self):
        leader, _ = self.generation('hold')
        log = self.dir / 'old.log'
        log.write_bytes(b'linux-display guest-policy retained fd=9\nfrostline-relaunch generation=2\n')
        got = GP.display_policy_held(self.dir, log, log.stat().st_size, leader.pid)
        self.assertEqual((got['ok'], got['logged']), (False, False))

    def test_a_pid_file_naming_another_process_is_not_the_app(self):
        leader, pid_file = self.generation('hold')
        other = subprocess.Popen(['sleep', '30'])
        self.addCleanup(lambda: (other.kill(), other.wait()))
        pid_file.write_text('%d\n' % other.pid)
        self.assertFalse(GP.app_below(self.dir, pid_file, leader.pid))
        pid_file.write_text('not a pid\n')
        self.assertFalse(GP.app_below(self.dir, pid_file, leader.pid))


if __name__ == '__main__':
    unittest.main()
