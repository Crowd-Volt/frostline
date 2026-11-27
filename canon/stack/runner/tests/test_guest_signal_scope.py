"""#1023 review B: on Landlock ABI 6 or later the guest ruleset scopes signals. A guest (restricted with the ruleset) cannot
signal its parent (DisplayHost) or a process outside its domain; it can still signal itself and its own child, and its
parent can still signal it."""

import ctypes
import importlib.util
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location('guest_policy', ROOT / 'runtime/arm-cpu-query/guest_policy.py')
GP = importlib.util.module_from_spec(spec)
spec.loader.exec_module(GP)

GUEST = r'''
import ctypes, json, os, signal, subprocess, sys
libc = ctypes.CDLL(None, use_errno=True)
assert libc.prctl(38, 1, 0, 0, 0) == 0   # PR_SET_NO_NEW_PRIVS
assert libc.syscall(ctypes.c_long(446), ctypes.c_int(int(sys.argv[1])), ctypes.c_uint(0)) == 0   # landlock_restrict_self
def can(pid):
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return False
child = subprocess.Popen(['sleep', '30'])
out = {'parent': can(os.getppid()), 'outside': can(int(sys.argv[2])), 'self': can(os.getpid()), 'own_child': can(child.pid)}
child.kill(); child.wait()
print(json.dumps(out), flush=True)
sys.stdin.read()
'''


def abi():
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    return libc.syscall(ctypes.c_long(444), None, ctypes.c_size_t(0), ctypes.c_uint(1))


@unittest.skipUnless(platform.system() == 'Linux' and abi() >= 6, 'needs Landlock ABI 6 (Linux 6.12)')
class GuestSignalScope(unittest.TestCase):
    def test_sibling_guests_are_separate_domains(self):
        """Two guests restricted with the same ruleset: neither can signal the other, and kill(pid, 0) on the live sibling
        raises EPERM (not ESRCH), which is what a guest-side liveness probe has to treat as alive."""
        probe = (r'''
import ctypes, errno, os, sys
libc = ctypes.CDLL(None, use_errno=True)
assert libc.prctl(38, 1, 0, 0, 0) == 0
assert libc.syscall(ctypes.c_long(446), ctypes.c_int(int(sys.argv[1])), ctypes.c_uint(0)) == 0
print('ready', flush=True)
line = sys.stdin.readline().strip()
if line:
    try:
        os.kill(int(line), 0)
        print('allowed', flush=True)
    except OSError as e:
        print(errno.errorcode[e.errno], flush=True)
    sys.stdin.read()
''')
        with tempfile.TemporaryDirectory() as d:
            rules = GP.guest_ruleset([d])
            guests = []
            for _ in range(2):
                g = subprocess.Popen([sys.executable, '-c', probe, str(rules)], pass_fds=(rules,),
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
                self.addCleanup(lambda g=g: (g.poll() is None and g.kill(), g.wait(), g.stdout.close(), g.stdin.close()))
                self.assertEqual(g.stdout.readline().strip(), 'ready')
                guests.append(g)
            os.close(rules)
            for asking, other in (guests, guests[::-1]):
                asking.stdin.write('%d\n' % other.pid)
                asking.stdin.flush()
                self.assertEqual(asking.stdout.readline().strip(), 'EPERM')

    def test_scope(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            rules = GP.guest_ruleset([d])
            outside = subprocess.Popen(['sleep', '30'])
            self.addCleanup(lambda: (outside.kill(), outside.wait()))
            guest = subprocess.Popen([sys.executable, '-c', GUEST, str(rules), str(outside.pid)], pass_fds=(rules,),
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            self.addCleanup(lambda: (guest.poll() is None and guest.kill(), guest.wait(), guest.stdout.close()))
            os.close(rules)
            got = json.loads(guest.stdout.readline())
            self.assertEqual(got, {'parent': False, 'outside': False, 'self': True, 'own_child': True})
            os.kill(guest.pid, 0)   # the parent (DisplayHost's place) still signals the guest
            guest.stdin.close()


if __name__ == '__main__':
    unittest.main()
