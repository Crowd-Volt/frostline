"""lab 4 L4-0143: `add` under load. (1) The order step waits only for the tracer writing its own record. (2) The background
order pass treats a loaded host as busy. (3) `down` of a launch without a first UI tells its tracer to quit without a record.
Run: python3 -m unittest canon/stack/tools/tests/test_add_load.py"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_kit = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_HOME', _kit.name)
os.environ.setdefault('FROSTLINE_STATE', _kit.name)
spec =importlib.util.spec_from_file_location('frostline_cli_addload', Path(__file__).resolve().parents[1] / 'frostline_core.py')
fl = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(fl)


class TracerMatch(unittest.TestCase):
    def test_only_own_record(self):
        with tempfile.TemporaryDirectory() as d:
            mine, other = Path(d, 'oMINE.order.marshal'), Path(d, 'oOTHER.order.marshal')
            # a stand-in with a tracer's argv: python3 -c <sleep> READAHEAD_TOOL trace RECORD STOP
            p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)', str(fl.READAHEAD_TOOL), 'trace', str(other),
                                  str(Path(d, 'x.stop'))])
            try:
                for _ in range(50):
                    if p.pid in fl._readahead_tracers():
                        break
                    time.sleep(0.05)
                self.assertIn(p.pid, fl._readahead_tracers())             # any tracer, as before
                self.assertIn(p.pid, fl._readahead_tracers([other]))      # its own record
                self.assertNotIn(p.pid, fl._readahead_tracers([mine]))    # another app's record: not waited on
            finally:
                p.kill()
                p.wait()


class LoadGate(unittest.TestCase):
    def test_loaded_host_is_busy(self):
        with mock.patch.object(fl, 'stored_sessions', return_value={}), mock.patch.object(fl, 'REORDER_LOAD_MAX', 0.75), \
                mock.patch.object(fl.os, 'sched_getaffinity', return_value={0, 1, 2, 3}):
            with mock.patch.object(fl.os, 'getloadavg', return_value=(5.6, 5.0, 4.0)):
                self.assertFalse(fl._fg_quiet(0)[0])
            with mock.patch.object(fl.os, 'getloadavg', return_value=(1.0, 1.0, 1.0)):
                self.assertTrue(fl._fg_quiet(0)[0])
            with mock.patch.object(fl, 'REORDER_LOAD_MAX', 0), mock.patch.object(fl.os, 'getloadavg', return_value=(9.0, 9.0, 9.0)):
                self.assertTrue(fl._fg_quiet(0)[0])                       # 0 = gate off

    def test_an_unclaimed_standby_is_quiet(self) -> None:
        """#3334: add leaves every new build's order record to this pass; a warm-pool standby (booted after any down) kept the
        host from ever being quiet (MEASURED lab 13, 4.38.45: the pass still waiting after 1160 s at load 0.5 on 8 CPUs)"""
        old = time.time() - 600
        standby = {'state': 'standby', 'device': 'p3', 't_up': old, 'standby': {'pool': True}}
        claimed = dict(standby, state='ready', standby={'pool': True, 'claimed_at': old})
        with mock.patch.object(fl, 'REORDER_LOAD_MAX', 0), mock.patch.object(fl, 'supervisor_alive', return_value=True):
            with mock.patch.object(fl, 'stored_sessions', return_value={'p3': standby}):
                self.assertTrue(fl._fg_quiet(0)[0])
            with mock.patch.object(fl, 'stored_sessions', return_value={'p3': claimed}):
                self.assertFalse(fl._fg_quiet(0)[0])                      # claimed: somebody's device


if __name__ == '__main__':
    unittest.main()
