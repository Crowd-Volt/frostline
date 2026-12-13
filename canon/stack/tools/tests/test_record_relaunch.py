"""lab 4 t86: a take that is running when the app is relaunched natively follows the new generation: the runner keeps the
old frames/ as frames.g<N> and DisplayHost starts again on a fresh frames/ (count from 1). Before, the take kept its maps on
the renamed files and recorded nothing after the relaunch (a ticket-buying flow, 4.36: 33 frames in 82 s, restarts 0)."""
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_record as REC  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402
from test_record import FakeCompositor  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


class RelaunchTest(unittest.TestCase):
    def test_take_follows_a_relaunch(self):
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d) / 'frames', Path(d) / 'out'
            fr.mkdir()
            # Each compositor presents its next frame once the recorder has taken the last one (taken=), so what is asserted is what
            # the recorder does with each present and with the relaunch, not that its thread gets CPU within 10 ms: on a busy box it
            # missed frames and "frames after the relaunch were lost" (35 of 45 runs at load 45). The second generation counts from 1
            # again, so its pacing looks only at the rows made from its own presents on.
            first = FakeCompositor(fr, 40, 1 / 100.0, taken=lambda: rec.rows[-1]['count'] if rec.rows else 0)
            rec = REC.Recorder(fr, out, 10.0, writers=2)
            t = threading.Thread(target=lambda: setattr(self, 'summ', rec.run()))
            t.start()
            time.sleep(0.2)
            first.start()
            first.join()
            time.sleep(0.15)
            fr.rename(Path(d) / 'frames.g1')   # the runner keeps generation 1 ...
            time.sleep(0.3)                     # ... a moment with no frames/ at all ...
            fr.mkdir()                          # ... and DisplayHost 2 starts on a fresh one
            second = FakeCompositor(fr, 40, 1 / 100.0, taken=lambda: max(
                (r['count'] for r in list(rec.rows) if second.times and r['present_ns'] >= second.times[0]), default=0))
            second.start()
            second.join()
            time.sleep(0.3)
            (out / 'stop').write_text('')
            t.join(10)
            s = self.summ
            self.assertEqual(s['restarts'], 1)
            rows = json.loads((out / 'frames.json').read_text())['frames']
            after = [r for r in rows if r['present_ns'] >= second.times[0]]
            self.assertGreaterEqual(len(after), 35, 'frames after the relaunch were lost')
            self.assertEqual(sorted({r['present_ns'] for r in after}), sorted(set(second.times) & {r['present_ns'] for r in after}))

    def test_other_size_is_not_followed(self):
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d) / 'frames', Path(d) / 'out'
            fr.mkdir()
            first = FakeCompositor(fr, 10, 1 / 100.0)
            rec = REC.Recorder(fr, out, 3.0, writers=1)
            t = threading.Thread(target=lambda: setattr(self, 'summ', rec.run()))
            t.start()
            time.sleep(0.2)
            first.start()
            first.join()
            fr.rename(Path(d) / 'frames.g1')
            fr.mkdir()
            (fr / 'display.present').write_bytes(b'\0' * 4096)   # header still zero: not a valid present record yet
            (fr / 'display.rgba').write_bytes(b'\0' * 16)
            time.sleep(0.4)
            (out / 'stop').write_text('')
            t.join(10)
            self.assertEqual(self.summ['restarts'], 0)


if __name__ == '__main__':
    unittest.main()
