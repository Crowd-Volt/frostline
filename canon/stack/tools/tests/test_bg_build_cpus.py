"""canon4.37.9 (setup 4c, root's decision of 2026-11-19): the shared-cache build runs on every host CPU (its unit is at
CPUWeight=idle) and on the background quarter only while a foreground launch is before its first screen; the order-record and
LaunchServices passes keep the quarter; FROSTLINE_BG_CPUS=quarter keeps the old rule.
Run: python3 -m unittest canon/stack/tools/tests/test_bg_build_cpus.py"""
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-bgcpus-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import session_store_fake as SSF  # noqa: E402


class BuildCpus(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'devices').mkdir()
        for p in (mock.patch.object(F, 'AGENT_ROOT', self.root), mock.patch.object(F, 'host_cpus', return_value=list(range(8))),
                  mock.patch.dict(os.environ, {'FROSTLINE_BG_CPUS': 'auto'})):
            p.start()
            self.addCleanup(p.stop)

    def session(self, device, **kw):
        d = self.root / 'devices' / device if device else self.root
        d.mkdir(parents=True, exist_ok=True)
        SSF.put(d, dict({'id': 'x', 't_up': time.time()}, **kw))

    def test_every_cpu_when_no_launch_is_before_its_first_screen(self):
        with mock.patch.object(F, 'supervisor_alive', return_value=True):
            self.assertEqual(F._bg_build_cpus(), list(range(8)))            # no session at all
            self.session('d1', state='ready', supervisor_pid=1)
            self.session(F.BG_DEVICE, state='booting', supervisor_pid=1)     # the build's own launch does not count
            self.session(F.LS_DEVICE, state='booting', supervisor_pid=1)     # nor the LaunchServices prep
            self.assertFalse(F._bg_fg_booting())
            self.assertEqual(F._bg_build_cpus(), list(range(8)))
            self.assertEqual(F._bg_cpus(), '6-7')                            # the other passes keep the quarter

    def test_the_quarter_while_a_launch_boots(self):
        for state in ('booting', 'first-ui', 'preparing'):
            with self.subTest(state=state), mock.patch.object(F, 'supervisor_alive', return_value=True):
                self.session('d1', state=state, supervisor_pid=1)
                self.assertTrue(F._bg_fg_booting())
                self.assertEqual(F._bg_build_cpus(), [6, 7])
        with mock.patch.object(F, 'supervisor_alive', return_value=False):
            self.session('d1', state='booting', supervisor_pid=1)             # a dead launch does not hold the build back
            self.assertFalse(F._bg_fg_booting())
            self.session(None, state='booting', t_up=time.time())            # a solo launch whose supervisor has not started yet
            self.assertTrue(F._bg_fg_booting())
            self.session(None, state='booting', t_up=time.time() - 601)
            self.assertFalse(F._bg_fg_booting())
        for state in ('ready', 'stopping', 'ended', 'failed'):
            with self.subTest(state=state), mock.patch.object(F, 'supervisor_alive', return_value=True):
                self.session(None, state=state, supervisor_pid=1)
                self.session('d1', state=state, supervisor_pid=1)
                self.assertFalse(F._bg_fg_booting())

    def test_one_cpu_host_and_the_old_rule(self):
        with mock.patch.object(F, 'host_cpus', return_value=[0, 1, 2, 3]):
            self.assertEqual(F._bg_build_cpus(booting=False), [0, 1, 2, 3])
            self.assertEqual(F._bg_build_cpus(booting=True), [3])
            with mock.patch.dict(os.environ, {'FROSTLINE_BG_CPUS': 'quarter'}):
                self.assertEqual(F._bg_build_cpus(booting=False), [3])
                with mock.patch.object(F, '_bg_processes', return_value={11}):
                    self.assertIsNone(F._bg_retune())

    def test_retune_moves_only_this_users_processes_that_differ(self):
        calls = []
        affinity = {11: {6, 7}, 12: set(range(8)), 13: {6, 7}}

        def run(argv, **kw):
            calls.append(argv)
            return types.SimpleNamespace(returncode=0)

        def stat(path):
            pid = int(str(path).rsplit('/', 1)[1])
            if pid == 14:
                raise FileNotFoundError(path)   # ended meanwhile
            return types.SimpleNamespace(st_uid=os.getuid() + (1 if pid == 13 else 0))
        with mock.patch.object(F, '_bg_processes', return_value={11, 12, 13, 14}), mock.patch.object(F.subprocess, 'run', run), \
                mock.patch.object(F.os, 'stat', stat), mock.patch.object(F.os, 'sched_getaffinity', lambda pid: affinity[pid]):
            self.assertEqual(F._bg_retune(booting=False), 1)
            self.assertEqual(calls, [['taskset', '-a', '-c', '-p', '0-7', '11']])
            calls.clear()
            self.assertEqual(F._bg_retune(booting=True), 1)
            self.assertEqual(calls, [['taskset', '-a', '-c', '-p', '6-7', '12']])
        with mock.patch.object(F, '_bg_processes', return_value=set()) as asked:
            self.assertIsNone(F._bg_retune(booting=False))
        asked.assert_called_once_with((F.BG_DEVICE,))   # never a quiet start on bgls


if __name__ == '__main__':
    unittest.main()
