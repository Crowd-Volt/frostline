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


class TraceAbort(unittest.TestCase):
    def test_abort_only_without_first_ui(self):
        with tempfile.TemporaryDirectory() as d:
            stop = str(Path(d, '.trace-1.stop'))
            fl._trace_abort({'readahead_trace_stop': stop, 'first_ui': 123.0})
            self.assertFalse(os.path.exists(stop + '.abort'))             # reached first UI: the tracer stops on its own
            fl._trace_abort({'readahead_trace_stop': stop})
            self.assertTrue(os.path.exists(stop + '.abort'))
            fl._trace_abort({})                                           # no tracer: nothing


if __name__ == '__main__':
    unittest.main()
