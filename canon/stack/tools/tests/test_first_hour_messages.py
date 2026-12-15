"""First-hour dogfood (12-14, fresh VM, sealed 4.38.39): the words a new user met when the first launch failed.

- A launch refused in 2.5 s answered "home not ready within 300 s ... Reached: cleanup-done". A launch that is over says so, with
  the step that refused it and what to run.
- `run show` pointed at `frostline doctor RUN` (removed: autopsy) and at a native log a launch refused before iOS never has.
- An agent's `d.up` while the box was held said only "up failed (busy)"; the CLI said who held it and the command that frees it.
"""

import inspect
import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import frostline_errors as ERR  # noqa: E402
import frostline_run as RUN  # noqa: E402
import frostline_runs as FRU  # noqa: E402
from frostline_commands import up_effects  # noqa: E402

RESULT = {
    "status": "blocked",
    "error": "RuntimeError('runtime-before failed')",
    "steps": [
        {"name": "core-authenticated", "exit": 0},
        {"name": "runtime-before", "exit": 2},
    ],
}


class ALaunchThatEndedSaysWhy(unittest.TestCase):
    def test_a_refused_runtime_names_the_tree_and_doctor(self) -> None:
        msg, extra = ERR.launch_ended_early(RESULT)
        self.assertEqual(
            msg,
            "the launch ended before the home screen: the installed iOS runtime does not match its manifest, so every "
            "launch is refused before iOS starts",
        )
        self.assertEqual(
            (extra["why"], extra["step"]), ("ended-early", "runtime-before")
        )
        self.assertTrue(extra["next"].startswith("frostline doctor"), extra)
        self.assertNotIn("within", msg)

    def test_another_step_a_session_reason_or_nothing(self) -> None:
        other = {
            "steps": [{"name": "app-before", "exit": 1}],
            "error": "RuntimeError('x')",
        }
        self.assertIn("its step app-before failed", ERR.launch_ended_early(other)[0])
        self.assertIn(
            "the unit stopped", ERR.launch_ended_early(None, "the unit stopped")[0]
        )
        self.assertIn(
            "RuntimeError('x')",
            ERR.launch_ended_early({"error": "RuntimeError('x')"})[0],
        )
        for bad in (None, "", "{", [], {"steps": "x"}):
            with self.subTest(result=bad):
                msg, extra = ERR.launch_ended_early(bad)
                self.assertEqual(
                    msg,
                    "the launch ended before the home screen: no reason was recorded",
                )
                self.assertEqual(extra["next"], "frostline autopsy   (what went wrong)")

    def test_finish_launch_asks_whether_the_launch_ended_before_calling_it_a_timeout(
        self,
    ) -> None:
        src = inspect.getsource(up_effects.finish_launch)
        self.assertLess(
            src.index('"cleanup-done" in host.phases('),
            src.index("host.ERR.home_not_ready("),
        )
        self.assertIn(
            "FRU.read_guest_json(",
            src[src.index('"cleanup-done"') : src.index("host.ERR.home_not_ready(")],
        )


class RunShowPointsAtCommandsThatExist(unittest.TestCase):
    def test_no_removed_doctor_run_hint(self) -> None:
        src = inspect.getsource(FRU)
        self.assertNotIn("frostline doctor %s", src)
        self.assertIn("frostline autopsy --run %s", src)
        self.assertIn("--launcher   (the launch\\'s own lines)", src)


class Client:
    def __init__(self, reply: dict[str, Any]) -> None:
        self.reply = reply

    def __call__(self, argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
        return {**self.reply, "cmd": argv[3]}


BUSY = {
    "ok": False,
    "error": "busy",
    "message": "A solo session of Preferences (started 21:23, 2 min ago, ends by 21:46) is using the whole box; devices can "
    "start once it ends. Wait for it, or run `frostline down` and try again.",
    "next": "frostline down",
}


class AnAgentsBusyUpSaysWhoHoldsTheBox(unittest.TestCase):
    def up(self, reply: dict[str, Any]) -> dict[str, Any]:
        broker = RUN.Broker(
            Client(reply), run_id="r-busy", device="a-sessa", journal=False
        )
        return broker.handle(
            {"op": "device", "args": {"path": "up", "options": {"app": "settings"}}}
        )

    def test_the_core_s_words_reach_the_script(self) -> None:
        got = self.up(BUSY)
        self.assertEqual((got["ok"], got["error"]), (False, "busy"), got)
        self.assertEqual(got["message"], BUSY["message"])
        self.assertEqual(got["next"], "frostline down")

    def test_a_path_or_unprintable_words_are_not_shown(self) -> None:
        for message in ("/var/lib/frostline/x holds it", "a\x1b[31mb", "x" * 401):
            with self.subTest(message=message[:20]):
                got = self.up({**BUSY, "message": message})
                self.assertEqual(got["message"], "up failed (busy)")


if __name__ == "__main__":
    unittest.main()


class TheGoProgressLearnsALaunchIsUncached(unittest.TestCase):
    def test_boot_launch_answers_uncached_from_the_cache_warning(self) -> None:
        from frostline_commands import lifecycle

        src = inspect.getsource(lifecycle)
        self.assertIn('keep["uncached"] = bool(launched.get("cache_warning"))', src)
        self.assertIn('"launch": {**keep,', src)
