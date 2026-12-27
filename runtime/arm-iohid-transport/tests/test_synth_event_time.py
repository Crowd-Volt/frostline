"""A UI test's event reaches the app with the time it came with, not with the time of its arrival, and a move on the beat of its gesture
(iohid_touch_injector.m synth_event_time, synth_move_time).

The functions are cut out of the injector and compiled. A gesture as XCTest plays it goes through them, each event sent and brought a little
late, and the times that come out are put into the arithmetic by which UIScrollView throws a list; where they are asked is read from the source."""
import ctypes
import random
import subprocess
import tempfile
import unittest
from pathlib import Path

INJECTOR = Path(__file__).resolve().parents[1] / 'iohid_touch_injector.m'
SECOND = 24_000_000   # 24 MHz, as on the machine
# a drag of XCTest at 1500 points a second from 700 to 250, as an app hears it: one place every sixtieth of a second
PLACES = (700, 680.748, 658.307, 633.731, 607.664, 580.545, 552.697, 524.375, 495.800, 467.164, 438.655, 410.469, 382.818, 355.951, 330.177, 305.906, 283.726,
          264.551, 250.0)


def goes_on(times):
    """how many points a list goes on after the finger left it: UIScrollView's own numbers, fitted on 12 throws to 6 millionths of the speed"""
    c, b, a = [(PLACES[k - 1] - PLACES[k]) / ((times[k] - times[k - 1]) * 1000 / SECOND) for k in (-1, -2, -3)]
    return 495.5 * (0.6 * a + 0.35 * b + 0.05 * c)


class SynthEventTimeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = INJECTOR.read_text()
        cls.body = '#include <stdint.h>\n'
        for name in 'synth_event_time', 'synth_move_time':
            start = cls.text.index(f'static uint64_t {name}(')
            cls.body += cls.text[start + len('static '):cls.text.index('\n}\n', start) + 3]

    def setUp(self):   # a library of its own each time: the functions remember the event before
        tmp = tempfile.TemporaryDirectory(prefix='synth-event-time-')
        self.addCleanup(tmp.cleanup)
        (Path(tmp.name) / 't.c').write_text(self.body)
        lib = f'{tmp.name}/t.so'
        subprocess.run(['cc', '-O1', '-Wall', '-Wextra', '-Werror', '-shared', '-fPIC', '-o', lib, f'{tmp.name}/t.c'], check=True, capture_output=True, text=True)
        c = ctypes.CDLL(lib)
        self.f, self.m = c.synth_event_time, c.synth_move_time
        self.f.argtypes, self.f.restype = [ctypes.c_uint64] * 3, ctypes.c_uint64
        self.m.argtypes, self.m.restype = [ctypes.c_uint64, ctypes.c_int, ctypes.c_uint64], ctypes.c_uint64

    def at(self, due, now):
        return self.f(due, now, 10 * SECOND)

    def moves(self, times):
        """what the app is told of a finger that goes down 0.08 s before the first of TIMES and is lifted after the last"""
        self.m(times[0] - SECOND // 12, 0, SECOND)
        told = [self.m(t, 1, SECOND) for t in times]
        self.assertEqual(self.m(times[-1] + 9, 0, SECOND), times[-1] + 9)
        return told

    def test_the_way_to_the_app_does_not_change_a_throw(self):
        rng = random.Random(1)
        sent = [100 * SECOND + k * SECOND // 60 for k in range(len(PLACES))]
        ends, on_arrival = [], []
        for turn in range(20):
            shift = turn * 5 * SECOND
            came = [d + shift + rng.randrange(SECOND // 200) for d in sent]   # up to 5 ms on its way
            ends.append(goes_on([self.at(d + shift, n) for d, n in zip(sent, came)]))
            on_arrival.append(goes_on(came))
        self.assertLess(max(ends) - min(ends), 0.01)
        self.assertAlmostEqual(ends[0], 616.8, delta=0.2)
        self.assertGreater(max(on_arrival) - min(on_arrival), 50)   # what it would be with the time of arrival

    def test_a_player_that_wakes_unevenly_does_not_change_a_throw(self):
        rng = random.Random(2)
        ends, as_sent = [], []
        for turn in range(200):
            due = [(100 + turn * 5) * SECOND + k * SECOND // 60 for k in range(len(PLACES))]
            sent = [d - SECOND // 1000 + min(int(rng.expovariate(1 / 0.0001) * SECOND) + SECOND // 20000, SECOND // 1000) for d in due]
            told = self.moves(sent)
            self.assertTrue(all(t <= s for t, s in zip(told, sent)))   # none later than it was sent
            self.assertTrue(all(a < b for a, b in zip(told, told[1:])))
            ends.append(goes_on(told))
            as_sent.append(goes_on(sent))
        self.assertLess(sum(abs(e - 616.8) > 1 for e in ends), 6)
        self.assertGreater(sum(abs(e - 616.8) > 1 for e in as_sent), 100)   # without the beat

    def test_another_rhythm_and_a_gap_stay_as_they_are(self):
        for step in SECOND // 120, SECOND // 50, SECOND // 10:
            times = [500 * SECOND + k * step for k in range(12)]
            self.assertEqual(self.moves(times), times, step)
        held = [900 * SECOND + k * SECOND // 60 for k in range(4)]
        held += [held[-1] + SECOND * 7 // 1000 + k * SECOND // 60 for k in range(1, 4)]   # a hand that stops for 7 ms
        self.assertEqual(self.moves(held)[4:], held[4:])

    def test_a_rhythm_that_only_comes_near_to_ours_stays_as_it_is(self):
        for ms in 17, 17.2, 17.5, 34:   # a sixtieth of a second, rounded by whoever wrote the moves down
            times = [500 * SECOND + round(k * ms * SECOND / 1000) for k in range(19)]
            told = self.moves(times)
            self.assertEqual(told[6:], times[6:], ms)   # the end of a gesture is what throws
            self.assertAlmostEqual(goes_on(told), goes_on(times), delta=0.01)
        times = [600 * SECOND + k * SECOND // 60 + (k * 7 % 5) * SECOND // 10000 for k in range(19)]   # the next gesture is on the beat again
        self.assertEqual({b - a for a, b in zip(self.moves(times), self.moves(times)[1:])}, {SECOND // 60})

    def test_an_event_without_a_time_of_ours_gets_the_time_of_its_arrival(self):
        for now, due in (1000, 0), (1001, 1001 * SECOND + 1), (1002, 992 * SECOND - 1):
            self.assertEqual(self.at(due, now * SECOND), now * SECOND)
        self.assertEqual(self.at(993 * SECOND + 1, 1003 * SECOND), 1002 * SECOND)   # an old one of ours is one of ours

    def test_no_event_is_older_than_the_one_before_it(self):
        self.assertEqual(self.at(0, 50 * SECOND), 50 * SECOND)
        self.assertEqual(self.at(49 * SECOND, 51 * SECOND), 50 * SECOND)
        self.assertEqual(self.at(51 * SECOND, 52 * SECOND), 51 * SECOND)

    def test_a_clock_that_starts_again_does_not_hold_the_events(self):
        self.assertEqual(self.at(50 * SECOND, 50 * SECOND), 50 * SECOND)
        self.assertEqual(self.at(3 * SECOND, 4 * SECOND), 3 * SECOND)

    def test_every_event_of_a_test_is_told_with_it(self):
        decoded = self.text[self.text.index('int cv_iohid_touch_injector_dispatch_decoded('):self.text.index('enum { SYNTH_FINGER_WAIT_MS')]
        self.assertIn('ticks=synth_event_time(IOHIDEventGetTimeStamp(source),now,SYNTH_EVENT_OLD_S*1000000000ull*clock.denom/clock.numer);', decoded)
        self.assertEqual(decoded.count('mach_absolute_time()'), 1)
        self.assertIn('ticks=synth_move_time(ticks,phase==1,1000000000ull*clock.denom/clock.numer);', decoded[:decoded.index('event=make_touch(')])
        self.assertIn('moves&=f[k].phase==1;ticks=synth_move_time(ticks,moves,1000000000ull*clock.denom/clock.numer);', decoded[:decoded.index('event=make_multitouch(')])
        for made in ('make_touch(', 'make_multitouch(', 'make_key(', 'keyboard_attributes('):
            call = decoded[decoded.index(made):]
            self.assertIn('ticks', call[:call.index(';')], made)


if __name__ == '__main__':
    unittest.main()
