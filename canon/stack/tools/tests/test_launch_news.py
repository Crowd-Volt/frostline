"""The supervisor and a claim hear of the next step of a start when it happens: no look on a timer lies between them."""

import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

from _scratch import scratch_dir  # noqa: E402

# the machine of this test may have no kit
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-launch-news-"))

import frostline_core as F  # noqa: E402
import frostline_sessions as SS  # noqa: E402
from session_store_fake import session_store  # noqa: E402


class News(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.log = self.dir / "log"
        self.log.write_text("")

    def news(self, **paths: list[Path]) -> F._LaunchNews:
        news = F._LaunchNews(**paths)
        self.addCleanup(news.close)
        news.rest(0.02)
        return news

    def test_a_new_line_ends_the_rest(self) -> None:
        news = self.news(grows=[self.log])
        threading.Timer(0.05, lambda: self.log.write_text("ready\n")).start()
        t0 = time.monotonic()
        news.rest(30)
        self.assertLess(time.monotonic() - t0, 10)

    def test_a_line_written_before_the_rest_is_not_missed(self) -> None:
        news = self.news(grows=[self.log])
        self.log.write_text("ready\n")
        t0 = time.monotonic()
        news.rest(30)
        self.assertLess(time.monotonic() - t0, 10)

    def test_a_new_name_in_a_folder_ends_the_rest(self) -> None:
        news = self.news(gets=[self.dir])
        threading.Timer(0.05, (self.dir / "stop-s1").touch).start()
        t0 = time.monotonic()
        news.rest(30)
        self.assertLess(time.monotonic() - t0, 10)

    def test_a_file_that_is_not_there_yet_is_looked_for(self) -> None:
        news = F._LaunchNews(grows=[self.dir / "later"])
        self.addCleanup(news.close)
        t0 = time.monotonic()
        news.rest(30)
        self.assertLess(time.monotonic() - t0, 10)

    def test_a_log_that_never_rests_is_not_read_without_pause(self) -> None:
        news = self.news(grows=[self.log])
        t0 = time.monotonic()
        for _ in range(5):
            self.log.write_text("more\n")
            news.rest()
        self.assertGreaterEqual(time.monotonic() - t0, 5 * F._LaunchNews.FLOOR_S)


class Watch(unittest.TestCase):
    def test_the_apps_word_ends_the_wait_for_ready(self) -> None:
        # the watch's own interval is made so long that only the news can end the rest
        class Slow:
            ready_at = None

            def hold_deadline(self) -> float:
                return 0.0

            deferred_candidate = None
            s = {"id": "s1"}  # noqa: RUF012 - a stand-in

            def ready(self) -> float | None:
                return self.ready_at

            def awaits_word(self) -> bool:
                return True

            def interval(self) -> float:
                return 30.0

            def poll(self) -> None:
                if log.read_text():
                    self.ready_at = time.time()

        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "stderr.log"
            log.write_text("")
            news = F._LaunchNews(grows=[log])
            self.addCleanup(news.close)
            threading.Timer(0.05, lambda: log.write_text("ui-ready\n")).start()
            t0 = time.monotonic()
            with mock.patch.object(F, "DEVICE", None):
                F._wait_app_ready(
                    Slow(),
                    mock.Mock(poll=lambda: None),
                    Path(folder) / "stop",
                    time.time() + 60,
                    news=news,
                )
            self.assertLess(time.monotonic() - t0, 10)


class Claim(unittest.TestCase):
    def test_the_record_and_its_revision(self) -> None:
        with session_store() as store:
            store.put("d1", {"id": "s1", "state": "launching"})
            store.put("d1", {"id": "s1", "state": "ready"})
            self.assertEqual(SS.wait("d1", 1, 0.1), ({"id": "s1", "state": "ready"}, 2))

    def test_a_core_that_cannot_say_costs_a_moment_and_no_answer(self) -> None:
        with session_store() as store, mock.patch.object(F, "DEVICE", "d1"):
            store.fail = True
            t0 = time.monotonic()
            self.assertEqual(F._session_change(7, 30.0), 7)
            self.assertLess(time.monotonic() - t0, 10)


if __name__ == "__main__":
    unittest.main()
