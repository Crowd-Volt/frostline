"""SEC-2668 leftover readers: the services and Metal markers launch.py prints to RUN/run/launch.stdout.

The run folder is the device's to write. These readers used Path.read_text: no size cap, a link followed, and a FIFO in place of
the file blocked `down` (services learning), `relaunch --app` (the Metal check) or `up`'s answer on that read for good. Now each
reads by frostline_runs._own_file's rules: a regular file this uid owns, no link, no FIFO waited on, at most 1 MiB."""

import inspect
import os
import sys
import tempfile
import threading
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import frostline_runs as FRU  # noqa: E402
from frostline_commands import up_effects  # noqa: E402
from test_wait import F  # noqa: E402  (frostline_core with a scratch state)

METAL = "canon4.22 launch: indiummetal on for this Metal app (imports x; noindiummetal = off)\n"
SERVICES = "canon4.19 launch: services=False auto=True\n"


def returns[T](fn: Callable[..., T], *args: object) -> T:
    """FN(*ARGS) within 5 s, or the test fails (a FIFO read blocked it)"""
    out: list[T] = []
    t = threading.Thread(target=lambda: out.append(fn(*args)), daemon=True)
    t.start()
    t.join(5)
    if t.is_alive():
        raise AssertionError(
            f"{getattr(fn, '__name__', fn)} blocked on the run folder's launch.stdout"
        )
    return out[0]


class LaunchMarkers(unittest.TestCase):
    def setUp(self) -> None:
        self.d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.run_dir = self.d / "run"
        (self.run_dir / "run").mkdir(parents=True)
        self.out = self.run_dir / "run" / "launch.stdout"
        self.elsewhere = self.d / "elsewhere.txt"
        self.elsewhere.write_text(METAL + SERVICES)
        self.rows: dict[str, Any] = {}
        self.enterContext(mock.patch.object(F, "DEVICE", "a-1"))
        self.enterContext(mock.patch.object(F, "_learned_all", lambda: dict(self.rows)))
        self.enterContext(mock.patch.object(F, "_learned_put", self.rows.__setitem__))

    def s(self) -> dict[str, Any]:
        return {
            "id": "x",
            "run": str(self.run_dir),
            "app": {"bundle_id": "com.example.ice"},
            "ready_at": 1.0,
            "variant": "device",
        }

    def test_a_plain_record_is_read(self) -> None:
        self.out.write_text(METAL + SERVICES)
        self.assertIs(returns(F._session_metal_on, self.s()), True)
        self.assertEqual(
            returns(F._learn_services_at_down, self.s(), False)["state"], "pending"
        )

    def test_a_link_is_not_followed(self) -> None:
        self.out.symlink_to(self.elsewhere)
        self.assertIsNone(returns(F._session_metal_on, self.s()))
        self.assertIsNone(returns(F._learn_services_at_down, self.s(), False))
        self.assertEqual(self.rows, {})

    def test_a_fifo_does_not_hang_down_or_relaunch(self) -> None:
        os.mkfifo(self.out)
        self.assertIsNone(returns(F._session_metal_on, self.s()))
        self.assertIsNone(returns(F._learn_services_at_down, self.s(), False))

    def test_only_the_first_mebibyte_is_read(self) -> None:
        self.out.write_text("x" * (1 << 20) + "\n" + METAL + SERVICES)
        self.assertIs(returns(F._session_metal_on, self.s()), False)
        self.assertIsNone(returns(F._learn_services_at_down, self.s(), False))

    def test_own_text(self) -> None:
        self.out.write_text("abc\n")
        self.assertEqual(FRU.own_text(self.out), "abc\n")
        self.assertEqual(FRU.own_text(self.out, 2), "ab")
        self.assertIsNone(FRU.own_text(self.d / "missing"))
        self.assertIsNone(FRU.own_text(self.d))

    def test_up_reads_the_markers_the_same_way(self) -> None:
        # finish_launch's Metal and WebGL lines: no Path.read_text of the run's launch records
        src = inspect.getsource(up_effects.finish_launch)
        for name in ("launch.stdout", "launch.stderr"):
            self.assertTrue(
                f'FRU.own_text(run / "run/{name}")' in src,
                f"finish_launch reads {name} another way",
            )
            self.assertFalse(
                f'(run / "run/{name}").read_text' in src,
                f"finish_launch reads {name} with read_text",
            )


if __name__ == "__main__":
    unittest.main()
