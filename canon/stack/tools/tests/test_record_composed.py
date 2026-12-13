"""L4-0164: successful renders remain visible when presentations are unchanged."""
import json
import struct
import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_record as R
from _scratch import run_folder_tmp

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

class Composed(unittest.TestCase):
    def test_extension_compatibility_and_odd_sequence(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/'display.present'
            p.write_bytes(bytes(64))
            self.assertIsNone(R.read_composed(p))
            p.write_bytes(bytes(64)+struct.pack('<IIQQQ', 0x4f434c46, 1, 2, 120, 2_000_000_000))
            self.assertEqual(R.read_composed(p), {'count': 120, 'ns': 2_000_000_000})
            p.write_bytes(bytes(64)+struct.pack('<IIQQQ', 0x4f434c46, 1, 3, 120, 2_000_000_000))
            self.assertIsNone(R.read_composed(p))

    def test_composed_rate_independent_of_kept_rate(self):
        with tempfile.TemporaryDirectory() as d:
            r = R.Recorder(d, d, 2, raw=True)
            r.w, r.h, r.scale, r.clock = 2, 2, 1, 'present'
            r.started_ns, r.ended_ns = 1_000_000_000, 3_000_000_000
            r.compose_start = {'count': 60, 'ns': 1_000_000_000}
            r.compose_end = {'count': 180, 'ns': 3_000_000_000}
            r.rows = [{'i': 0, 'count': 1, 'present_ns': 1_000_000_000}, {'i': 1, 'count': 2, 'present_ns': 3_000_000_000}]
            r.counts = {'missed': 0, 'torn_retries': 0, 'restarts': 0, 'last_count': 2}
            s = r.finish()
            self.assertEqual(s['composed']['fps'], 60)
            self.assertEqual(s['capture_fps'], 0.5)
            self.assertEqual(s['kept'], 2)
            self.assertEqual(json.loads((Path(d)/'frames.json').read_text())['composed']['frames'], 120)

    def test_restart_does_not_report_partial_counter_rate(self):
        with tempfile.TemporaryDirectory() as d:
            r=R.Recorder(d,d,2,raw=True)
            r.w,r.h,r.scale,r.clock=2,2,1,'present'
            r.started_ns,r.ended_ns=1_000_000_000,3_000_000_000
            r.compose_start={'count':10,'ns':1_000_000_000}
            r.compose_end={'count':120,'ns':3_000_000_000}
            r.counts={'missed':0,'torn_retries':0,'restarts':1,'last_count':0}
            self.assertIsNone(r.finish()['composed']['fps'])

    def test_composed_rate_includes_idle_recording_time(self):
        with tempfile.TemporaryDirectory() as d:
            r=R.Recorder(d,d,10,raw=True,time_scale=(4,0))
            r.w,r.h,r.scale,r.clock=2,2,1,'present'
            r.started_ns,r.ended_ns=1_000_000_000,11_000_000_000
            r.compose_start={'count':10,'ns':1_000_000_000}
            r.compose_end={'count':70,'ns':2_000_000_000}
            r.counts={'missed':0,'torn_retries':0,'restarts':0,'last_count':0}
            c=r.finish()['composed']
            self.assertEqual(c['fps'],6)
            self.assertEqual(c['fps_wall'],1.5)

    def test_hash_preserves_region(self):
        r = R.Recorder('.', '.', 1, region=(0, 1, 2, 1)); r.w, r.h = 2, 3
        a = bytes(range(24))
        import hashlib
        self.assertEqual(r._region_hash(a), hashlib.blake2b(a[8:16], digest_size=8).digest())

if __name__ == '__main__': unittest.main()
