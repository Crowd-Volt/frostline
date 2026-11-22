"""lane active-density r3: the adaptive frame rate controller"""
import os
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_rate as RATE   # noqa: E402


class Rule(unittest.TestCase):
    def test_single_device_without_pressure_never_changes(self):
        d = RATE.Decider(enter=0.25, exit_=0.1, hold_s=20)
        for i in range(600):
            self.assertEqual(d.step(i * 0.1, 0.03, True), (60, None))

    def test_one_pressured_window_is_not_enough(self):
        d = RATE.Decider(enter=0.25, exit_=0.1, hold_s=20)
        self.assertEqual(d.step(0.0, 0.9, True), (60, None))
        self.assertEqual(d.step(0.1, 0.0, True), (60, None))
        self.assertEqual(d.step(0.2, 0.9, True), (60, None))

    def test_two_pressured_rendering_windows_drop_to_30(self):
        d = RATE.Decider(enter=0.25, exit_=0.1, hold_s=20)
        d.step(0.0, 0.5, True)
        self.assertEqual(d.step(0.1, 0.5, True), (30, 1))

    def test_pressure_while_idle_does_not_count(self):
        d = RATE.Decider(enter=0.25, exit_=0.1, hold_s=20)
        for i in range(50):
            self.assertEqual(d.step(i * 0.1, 0.9, False), (60, None))

    def test_holds_30_then_restores_after_hold_without_pressure(self):
        d = RATE.Decider(enter=0.25, exit_=0.1, hold_s=20)
        d.step(0.0, 0.5, True)
        d.step(0.1, 0.5, True)
        self.assertEqual(d.step(10.0, 0.2, True), (30, None))   # still pressed (>= exit): the hold restarts
        self.assertEqual(d.step(29.9, 0.0, True), (30, None))
        self.assertEqual(d.step(30.0, 0.0, True), (60, 2))

    def test_never_below_30(self):
        d = RATE.Decider(enter=0.25, exit_=0.1, hold_s=20)
        seen = {d.step(i * 0.1, 1.0, True)[0] for i in range(500)}
        self.assertEqual(seen, {30, 60} & seen)
        self.assertNotIn(0, seen)
        self.assertTrue(all(h in (30, 60) for h in seen))

    def test_take_hold_restores_60_at_once(self):
        d = RATE.Decider(enter=0.25, exit_=0.1, hold_s=20)
        d.step(0.0, 0.5, True)
        d.step(0.1, 0.5, True)
        self.assertEqual(d.step(0.2, 0.9, True, held=True), (60, 3))
        self.assertEqual(d.step(0.3, 0.9, True, held=True), (60, None))
        self.assertEqual(d.step(0.4, 0.9, True), (60, None))   # one window after the hold is not enough


class Switches(unittest.TestCase):
    def test_off_reasons(self):
        on = {'FROSTLINE_ADAPTIVE_RATE': '1'}
        self.assertIn('off by default', RATE.why_off({}, env={}))
        self.assertIsNone(RATE.why_off({}, env=on))
        self.assertIsNone(RATE.why_off({'frame_rate_mode': 'adaptive'}, env={}))
        self.assertIn('off by default', RATE.why_off({}, env={'FROSTLINE_ADAPTIVE_RATE': '0'}))
        self.assertEqual(RATE.why_off({'frame_rate_mode': 'fixed'}, env=on), 'up --frame-rate fixed')
        self.assertEqual(RATE.why_off({'time_scale': {'n': 4}}, env=on), 'time scale')
        self.assertEqual(RATE.why_off({}, env=dict(on, FROSTLINE_CHILD_ENV_FROSTLINE_FRAME_STEP='/frames/display.step')), 'frame-step take')


class Pressure(unittest.TestCase):
    def test_parse(self):
        t = 'some avg10=1.00 avg60=0.50 avg300=0.10 total=123456\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=99\n'
        self.assertEqual(RATE.parse_some_total(t), 123456)
        self.assertIsNone(RATE.parse_some_total(''))


class PageLayout(unittest.TestCase):
    def test_page_fields_and_magic(self):
        with tempfile.TemporaryDirectory() as d:
            p = RATE.Page(d)
            p.write(30, 1)
            b = (Path(d) / 'display.rate').read_bytes()
            self.assertEqual(len(b), 4096)
            magic, ver, hz, reason, seq, changed, beat = struct.unpack_from(RATE.FMT, b, 0)
            self.assertEqual((magic, ver, hz, reason, seq), (RATE.MAGIC, 1, 30, 1, 2))
            self.assertEqual(b[0:4], b'FLRT')
            before = beat
            time.sleep(0.01)
            p.write(30, 0, beat_only=True)
            b = (Path(d) / 'display.rate').read_bytes()
            self.assertEqual(struct.unpack_from(RATE.FMT, b, 0)[2], 30)
            self.assertGreater(struct.unpack_from(RATE.FMT, b, 0)[6], before)
            p.close()
            self.assertEqual(struct.unpack_from(RATE.FMT, (Path(d) / 'display.rate').read_bytes(), 0)[2], 60)

    def test_refuses_a_symlink_the_guest_planted(self):
        with tempfile.TemporaryDirectory() as d:
            os.symlink('/etc/hostname', Path(d) / 'display.rate')
            with self.assertRaises(OSError):
                RATE.Page(d)

    def test_refuses_a_hard_link(self):
        with tempfile.TemporaryDirectory() as d:
            other = Path(d) / 'other'
            other.write_bytes(b'x')
            os.link(other, Path(d) / 'display.rate')
            with self.assertRaises(OSError):
                RATE.Page(d)
            self.assertEqual(other.read_bytes(), b'x')

    def test_read_effective(self):
        with tempfile.TemporaryDirectory() as d:
            page = bytearray(4096)
            struct.pack_into('<II', page, 0, RATE.PRESENT_MAGIC, 1)
            (Path(d) / 'display.present').write_bytes(bytes(page))
            self.assertIsNone(RATE.read_effective(d))
            struct.pack_into('<IIIIQ', page, 128, RATE.EFFECTIVE_MAGIC, 1, 30, 3, 77)
            (Path(d) / 'display.present').write_bytes(bytes(page))
            self.assertEqual(RATE.read_effective(d), {'hz': 30, 'changes': 3, 'since_ns': 77})
            struct.pack_into('<IIIIQ', page, 128, RATE.EFFECTIVE_MAGIC, 1, 7, 3, 77)   # anything but 30/60 is not a rate
            (Path(d) / 'display.present').write_bytes(bytes(page))
            self.assertIsNone(RATE.read_effective(d))


class Hold(unittest.TestCase):
    def test_marker_of_live_and_dead_process(self):
        with tempfile.TemporaryDirectory() as st:
            self.assertFalse(RATE.held(st, 'sid1'))
            m = RATE.hold_path(st, 'sid1')
            m.parent.mkdir()
            m.touch()
            self.assertTrue(RATE.held(st, 'sid1'))
            self.assertFalse(RATE.held(st, 'sid2'))
            p = subprocess.Popen(['true'])
            p.wait()
            dead = RATE.hold_path(st, 'sid2', p.pid)
            dead.touch()
            self.assertFalse(RATE.held(st, 'sid2'))
            self.assertFalse(dead.exists())


class ControllerLoop(unittest.TestCase):
    def test_controller_follows_pressure_and_writes_the_page(self):
        with tempfile.TemporaryDirectory() as d:
            frames, cg, st = Path(d) / 'frames', Path(d) / 'cg', Path(d) / 'state'
            frames.mkdir()
            cg.mkdir()
            st.mkdir()
            pres = bytearray(4096)
            struct.pack_into('<IIQQ', pres, 0, RATE.PRESENT_MAGIC, 1, 0, 0)
            (frames / 'display.present').write_bytes(bytes(pres))
            total = [0]

            def tick():   # the device renders and waits ~60% of each window
                total[0] += 60000
                (cg / 'cpu.pressure').write_text('some avg10=0 avg60=0 avg300=0 total=%d\nfull avg10=0 avg60=0 avg300=0 total=0\n' % total[0])
                with open(frames / 'display.present', 'r+b') as f:
                    f.seek(16)
                    n = struct.unpack('<Q', f.read(8))[0]
                    f.seek(16)
                    f.write(struct.pack('<Q', n + 3))
            tick()
            reports = []
            c = RATE.Controller('sid', st, frames, lambda: cg, reports.append, decider=RATE.Decider(0.25, 0.1, 0.5), window_s=0.1)
            c.start()
            try:
                deadline = time.time() + 10
                while time.time() < deadline and not any(r.get('hz') == 30 for r in reports):
                    tick()
                    time.sleep(0.1)
                self.assertTrue(any(r.get('hz') == 30 for r in reports), reports)
                page = (frames / 'display.rate').read_bytes()
                self.assertEqual(struct.unpack_from(RATE.FMT, page, 0)[2], 30)
                deadline = time.time() + 10   # pressure gone: back to 60 after the 0.5 s hold
                while time.time() < deadline and reports[-1].get('hz') != 60:
                    time.sleep(0.1)
                self.assertEqual(reports[-1].get('hz'), 60, reports)
            finally:
                c.stop()
                c.join(5)
            self.assertEqual(struct.unpack_from(RATE.FMT, (frames / 'display.rate').read_bytes(), 0)[2], 60)


    def test_a_relaunch_reopens_the_pressure_present_and_rate_handles(self):
        # `frostline relaunch` archives frames/ as frames.g1 and starts a new DisplayHost on a fresh frames/ with a new app unit
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            frames, cg1, cg2, st = root / 'frames', root / 'cg1', root / 'cg2', root / 'state'
            for x in (frames, cg1, cg2, st):
                x.mkdir()
            current = {'cg': cg1}
            totals = {cg1: 0, cg2: 0}

            def present(fr):
                pres = bytearray(4096)
                struct.pack_into('<IIQQ', pres, 0, RATE.PRESENT_MAGIC, 1, 0, 0)
                (fr / 'display.present').write_bytes(bytes(pres))

            def tick(fr):   # the device renders and waits ~60% of each window
                cg = current['cg']
                totals[cg] += 60000
                (cg / 'cpu.pressure').write_text('some avg10=0 avg60=0 avg300=0 total=%d\nfull avg10=0 avg60=0 avg300=0 total=0\n' % totals[cg])
                with open(fr / 'display.present', 'r+b') as f:
                    f.seek(16)
                    n = struct.unpack('<Q', f.read(8))[0]
                    f.seek(16)
                    f.write(struct.pack('<Q', n + 3))

            def hz_of(fr):
                try:
                    return struct.unpack_from(RATE.FMT, (fr / 'display.rate').read_bytes(), 0)[2]
                except (OSError, struct.error):
                    return None

            def until(cond, seconds=10):
                deadline = time.time() + seconds
                while time.time() < deadline and not cond():
                    tick(frames) if (frames / 'display.present').exists() else None
                    time.sleep(0.1)
                return cond()

            present(frames)
            tick(frames)
            reports = []
            c = RATE.Controller('sid', st, frames, lambda: current['cg'], reports.append, decider=RATE.Decider(0.25, 0.1, 60), window_s=0.1)
            c.start()
            try:
                self.assertTrue(until(lambda: hz_of(frames) == 30), 'first generation never reached 30 Hz')
                # the relaunch: old frames kept as frames.g1, a fresh frames/ with its own display.present, a new unit
                os.rename(frames, root / 'frames.g1')
                frames.mkdir()
                current['cg'] = cg2
                present(frames)
                self.assertTrue(until(lambda: (frames / 'display.rate').exists()), 'no display.rate in the new generation')
                self.assertTrue(until(lambda: hz_of(frames) == 30), 'the new generation was never slowed: the old handles are still in use')
                self.assertTrue(any(r.get('reason') == 'relaunch' and r.get('hz') == 60 for r in reports), reports)
                # and the archived generation is left alone
                old = (root / 'frames.g1' / 'display.rate').read_bytes()
                time.sleep(0.4)
                self.assertEqual((root / 'frames.g1' / 'display.rate').read_bytes(), old)
            finally:
                c.stop()
                c.join(5)
            self.assertFalse(c.is_alive())
            self.assertEqual(hz_of(frames), 60)

    def test_a_relaunch_starts_from_60_with_no_streak(self):
        dec = RATE.Decider(0.25, 0.1, 20)
        dec.step(0.0, 0.5, True)
        dec.step(0.1, 0.5, True)
        self.assertEqual(dec.hz, 30)
        dec.reset()
        self.assertEqual((dec.hz, dec.streak, dec.last_pressed), (60, 0, None))
        self.assertEqual(dec.step(1.0, 0.5, True), (60, None))   # one pressured window is not enough again


if __name__ == '__main__':
    unittest.main()
