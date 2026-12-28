"""Tests about times, on a machine that has much else to do."""
import threading
import time
import unittest

LATE = 0.03           # as long as the shortest pause in these tests
TRIES = 4


class Said:
    """What a test told its result, kept until it is known whether it counts."""

    failfast = shouldStop = buffer = tb_locals = False

    def __init__(self):
        self.calls = []
        self.wrong = False

    def __getattr__(self, name):
        if not name.startswith(('add', 'start', 'stop')):
            raise AttributeError(name)

        def call(*words):
            self.calls.append((name, words))
            self.wrong |= name in ('addFailure', 'addError', 'addUnexpectedSuccess') or name == 'addSubTest' and words[2] is not None

        return call

    def tell(self, result):
        for name, words in self.calls:
            if hasattr(result, name):
                getattr(result, name)(*words)


class Alarm:
    """How late a thread woke up that wanted to sleep for 10 ms, at the most."""

    def __enter__(self):
        self.late, self.over = 0, threading.Event()
        self.thread = threading.Thread(target=self.sleep, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.over.set()
        self.thread.join()

    def sleep(self):
        while not self.over.is_set():
            began = time.perf_counter()
            time.sleep(0.01)
            self.late = max(self.late, time.perf_counter() - began - 0.01)


class Timed(unittest.TestCase):
    """A test whose app, Metro and saves all have their times. If it fails while the machine itself was late, that says nothing, and it runs once more. A fault fails on a
    machine that is on time too, and there every failure counts."""

    def run(self, result=None):
        result = result if result is not None else self.defaultTestResult()
        for _ in range(TRIES):
            said = Said()
            with Alarm() as alarm:
                super().run(said)
            if not said.wrong or alarm.late < LATE:
                break
        said.tell(result)
        return result
