"""lab 4 t86: exec's default timeout, and `down` ending a stuck exec by exact PID (real processes, no device)."""
import contextlib
import json
import os
import subprocess
import sys
import textwrap
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from _scratch import scratch_dir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('FROSTLINE_HOME', str(Path(__file__).resolve().parents[2]))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='exec-stuck-'))
import frostline_core as F

HOLDER = textwrap.dedent('''
    import fcntl, os, subprocess, sys, time
    sys.path.insert(0, sys.argv[2])
    import frostline_exec as X
    state, slot = sys.argv[1], 0
    os.makedirs(os.path.join(state, 'exec-slots'), exist_ok=True)
    fd = os.open(os.path.join(state, 'exec-slots', '0.lock'), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    tool = subprocess.Popen(['sleep', '600'])
    X.slot_record(state, slot, program='stuck-tool', tool=tool.pid)
    print(tool.pid, flush=True)
    import signal
    signal.signal(signal.SIGTERM, signal.SIG_IGN)   # like an exec forwarding TERM to a tool that ignores it
    tool.wait()
''')


class StuckExec(unittest.TestCase):
    def setUp(self):
        self.state = Path(scratch_dir(self.addCleanup, prefix='exec-stuck-'))
        self.tools = str(Path(__file__).resolve().parents[1])

    def start_holder(self):
        p = subprocess.Popen([sys.executable, '-c', HOLDER, str(self.state), self.tools], stdout=subprocess.PIPE, text=True)
        tool = int(p.stdout.readline())
        return p, tool

    def test_down_ends_a_stuck_exec_and_its_tool(self):
        holder, tool = self.start_holder()
        with patch.object(F, 'STATE', self.state):
            rows = F.stop_execs(grace=0.5)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['pid'], holder.pid)
        self.assertTrue(rows[0]['released'])
        self.assertIn(tool, rows[0]['killed'])
        self.assertEqual(rows[0]['program'], 'stuck-tool')
        holder.wait(5)
        time.sleep(0.1)
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):   # reaped before the open, or between it and the read (ESRCH)
            self.assertEqual(Path('/proc/%d/stat' % tool).read_text().rsplit(')', 1)[1].split()[0], 'Z')

    def test_record_of_another_process_is_not_trusted(self):
        holder, tool = self.start_holder()
        rec = self.state / 'exec-slots' / '0.json'
        r = json.loads(rec.read_text())
        try:
            for name, changed in (('a reused PID: another pidfs inode', dict(r, ino=r['ino'] + 1)),
                                  ('a record that names no inode', {k: v for k, v in r.items() if k != 'ino'})):
                with self.subTest(name):
                    rec.write_text(json.dumps(changed))
                    with patch.object(F, 'STATE', self.state):
                        rows = F.stop_execs(grace=0.2)
                    self.assertEqual(rows[0]['error'], 'holder-changed')
                    self.assertIsNone(holder.poll())
        finally:
            holder.kill(); os.kill(tool, 9); holder.wait(5)

    def test_the_record_names_the_holder_by_its_pidfs_inode_not_proc(self):
        """#2134 B': the holder is a hidden core step under hidepid: its record carries no /proc start time to read back"""
        import frostline_sessions as SS
        holder, tool = self.start_holder()
        try:
            r = json.loads((self.state / 'exec-slots' / '0.json').read_text())
            self.assertEqual((r['pid'], r['ino']), (holder.pid, SS.pidfs_inode(holder.pid)))
            self.assertNotIn('start', r)
        finally:
            holder.kill()
            os.kill(tool, 9)
            holder.wait(5)

    def test_free_slots_are_left_alone(self):
        (self.state / 'exec-slots').mkdir(parents=True)
        (self.state / 'exec-slots' / '0.lock').write_text('')
        with patch.object(F, 'STATE', self.state):
            self.assertEqual(F.stop_execs(), [])


if __name__ == '__main__':
    unittest.main()
