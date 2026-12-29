"""What a failure on a machine that is late counts, and what one on a machine that is on time does."""
import unittest
from unittest import mock

import on_time


class Counts(unittest.TestCase):
    def outcome(self, body, late):
        """BODY is the test, called with the number of the try; LATE is how late the machine is in each."""
        tries = []

        class Test(on_time.Timed):
            def runTest(self):
                tries.append(1)
                body(self, len(tries))

        class Alarm:
            def __enter__(self):
                self.late = late[len(tries)]
                return self

            def __exit__(self, *_):
                pass

        result = unittest.TestResult()
        with mock.patch.object(on_time, 'Alarm', Alarm):
            Test().run(result)
        self.assertEqual(result.testsRun, 1)
        return len(tries), len(result.failures), len(result.errors), len(result.skipped)

    def test_a_failure_on_time_counts(self):
        self.assertEqual(self.outcome(lambda test, n: test.fail(), [0.001]), (1, 1, 0, 0))
        self.assertEqual(self.outcome(lambda test, n: 1 / 0, [0.001]), (1, 0, 1, 0))

    def test_one_on_a_late_machine_is_tried_again(self):
        self.assertEqual(self.outcome(lambda test, n: test.assertGreater(n, 2), [0.2, 0.2, 0.001]), (3, 0, 0, 0))

    def test_what_fails_each_time_fails(self):
        self.assertEqual(self.outcome(lambda test, n: test.fail(), [0.2] * 4), (4, 1, 0, 0))

    def test_a_part_of_a_test_that_fails_is_a_failure(self):
        def body(test, n):
            with test.subTest('one'):
                test.fail()
            with test.subTest('two'):
                pass

        self.assertEqual(self.outcome(body, [0.001]), (1, 1, 0, 0))

    def test_what_is_left_out_stays_so(self):
        self.assertEqual(self.outcome(lambda test, n: test.skipTest('no kit'), [0.2]), (1, 0, 0, 1))

    def test_the_alarm_hears_a_machine_that_sleeps(self):
        real = on_time.time.sleep
        with mock.patch.object(on_time.time, 'sleep', lambda seconds: real(0.2)):
            with on_time.Alarm() as alarm:
                real(0.3)
        self.assertGreater(alarm.late, on_time.LATE)


if __name__ == '__main__':
    unittest.main()
