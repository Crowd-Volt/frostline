"""W2-tap (lab 4 11-25): the opt-in CPU hold, and the tap-ready rule of `tap --text`.
Offline: the unit is a temp folder that names this process; the allowed CPUs are the test process's own."""

import argparse
import os
import sys
import tempfile
import unittest
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from _scratch import scratch_dir

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-burst-"))
sys.argv = ["frostline"]
import frostline_core as FL  # noqa: E402

ALLOWED = sorted(os.sched_getaffinity(0))


@unittest.skipIf(len(ALLOWED) < 2, "needs two allowed CPUs")
class CpuBurstTest(unittest.TestCase):
    def setUp(self) -> None:
        self.orig = os.sched_getaffinity(0)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.unit = Path(tmp.name)
        (self.unit / "cgroup.procs").write_text(f"{os.getpid()}\n")
        self.block = {ALLOWED[0]}
        os.sched_setaffinity(0, self.block)
        self.session = {"id": "s1", "cpus": sorted(self.block), "run": str(self.unit)}

    def tearDown(self) -> None:
        os.sched_setaffinity(0, self.orig)

    def burst(self, **env: str) -> "FL.CpuBurst":
        env = {"FROSTLINE_CPU_BURST": "1", **env}
        stack = [
            patch.object(FL, "host_cpus", lambda: ALLOWED),
            patch.object(FL, "_unit_cgroup_dir", lambda x: self.unit),
            patch.dict(os.environ, env),
        ]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)
        return FL.CpuBurst(self.session)

    def test_widens_then_returns_to_the_block(self) -> None:
        b = self.burst().start()
        self.assertTrue(b.on)
        self.assertEqual(os.sched_getaffinity(0), set(ALLOWED))
        with patch.object(FL, "read_session_raw", lambda: dict(self.session)):
            b.release()
        self.assertEqual(os.sched_getaffinity(0), self.block)
        b.release()  # twice is harmless

    def test_follows_a_block_the_core_moved_meanwhile(self) -> None:
        b = self.burst().start()
        moved = {"id": "s1", "cpus": [ALLOWED[1]]}
        with patch.object(FL, "read_session_raw", lambda: dict(moved)):
            b.release()
        self.assertEqual(os.sched_getaffinity(0), {ALLOWED[1]})

    def test_another_session_record_is_not_followed(self) -> None:
        b = self.burst().start()
        with patch.object(
            FL, "read_session_raw", lambda: {"id": "other", "cpus": [ALLOWED[1]]}
        ):
            b.release()
        self.assertEqual(os.sched_getaffinity(0), self.block)

    def test_off_switch(self) -> None:
        b = self.burst(FROSTLINE_CPU_BURST="0").start()
        self.assertFalse(b.on)
        self.assertEqual(os.sched_getaffinity(0), self.block)

    def test_a_device_that_already_has_every_cpu_is_left_alone(self) -> None:
        self.session["cpus"] = list(ALLOWED)
        b = self.burst().start()
        self.assertFalse(b.on)

    def test_no_budget_record_no_change(self) -> None:
        self.session.pop("cpus")
        self.assertFalse(self.burst().start().on)

    def test_unit_not_found_no_change(self) -> None:
        b = self.burst()
        with patch.object(FL, "_unit_cgroup_dir", lambda x: None):
            self.assertFalse(b.start().on)
        self.assertEqual(os.sched_getaffinity(0), self.block)

    def test_processes_of_another_user_are_skipped(self) -> None:
        other = os.getuid() + 1
        with patch.object(FL.os, "getuid", lambda: other):
            self.assertEqual(FL._set_unit_affinity(self.unit, ALLOWED), 0)
        self.assertEqual(os.sched_getaffinity(0), self.block)

    def test_a_hold_left_by_a_killed_verb_is_narrowed_by_the_next_one(self) -> None:
        os.sched_setaffinity(
            0, set(ALLOWED)
        )  # the killed verb never released: the device is wide
        b = self.burst().start()
        self.assertTrue(b.on, "found wide, still armed: the release must narrow it")
        with patch.object(FL, "read_session_raw", lambda: dict(self.session)):
            b.release()
        self.assertEqual(os.sched_getaffinity(0), self.block)

    def test_the_exit_hook_releases(self) -> None:
        hooks: list[Callable[[], None]] = []
        import atexit

        with (
            patch.object(atexit, "register", lambda fn, *a, **k: hooks.append(fn)),
            patch.object(atexit, "unregister", lambda fn: None),
        ):
            b = self.burst().start()
            self.assertEqual(hooks, [b.release])
            with patch.object(FL, "read_session_raw", lambda: dict(self.session)):
                hooks[0]()  # what interpreter exit runs
        self.assertEqual(os.sched_getaffinity(0), self.block)
        self.assertFalse(b.on)

    def test_a_sigterm_while_armed_exits_through_the_hooks_and_is_restored_on_release(
        self,
    ) -> None:
        import signal

        before = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, before)
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        b = self.burst().start()
        handler = cast(
            "Callable[[int, object], None]", signal.getsignal(signal.SIGTERM)
        )
        self.assertTrue(callable(handler) and handler is not signal.SIG_DFL)
        with self.assertRaises(SystemExit) as caught:
            handler(signal.SIGTERM, None)
        self.assertEqual(caught.exception.code, 143)
        with patch.object(FL, "read_session_raw", lambda: dict(self.session)):
            b.release()
        self.assertIs(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)

    def test_a_handler_installed_after_ours_is_not_replaced_on_release(self) -> None:
        import signal

        before = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, before)
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        b = self.burst().start()

        def later(signum: int, frame: object) -> None:
            return None

        signal.signal(
            signal.SIGTERM, later
        )  # something else took over while the verb ran
        with patch.object(FL, "read_session_raw", lambda: dict(self.session)):
            b.release()
        self.assertIs(signal.getsignal(signal.SIGTERM), later)

    def test_release_narrows_before_it_disarms(self) -> None:
        """a SIGTERM between the two steps must still find the hold armed (exit 143, the hook releases again)"""
        import signal

        before = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, before)
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        b = self.burst().start()
        order: list[str] = []
        real = FL._set_unit_affinity

        def narrow(unit: Path, cpus: Iterable[int]) -> None:
            order.append(
                f"narrow on={b.on} handler_ours={signal.getsignal(signal.SIGTERM) is b._handler}"
            )
            real(unit, cpus)

        with (
            patch.object(FL, "_set_unit_affinity", narrow),
            patch.object(FL, "read_session_raw", lambda: dict(self.session)),
        ):
            b.release()
        self.assertEqual(order, ["narrow on=True handler_ours=True"])
        self.assertFalse(b.on)
        self.assertIs(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)

    def test_the_stored_record_is_read_before_the_affinity_is_written(self) -> None:
        b = self.burst().start()
        events: list[str] = []

        def read() -> dict[str, object]:
            events.append("read")
            return dict(self.session)

        real = FL._set_unit_affinity

        def narrow(unit: Path, cpus: Iterable[int]) -> None:
            events.append("write")
            real(unit, cpus)

        with (
            patch.object(FL, "read_session_raw", read),
            patch.object(FL, "_set_unit_affinity", narrow),
        ):
            b.release()
        self.assertEqual(events, ["read", "write"])

    def test_a_store_that_does_not_answer_does_not_leave_the_device_wide(self) -> None:
        b = self.burst().start()

        def no_store() -> None:
            raise OSError("the core does not answer")

        with patch.object(FL, "read_session_raw", no_store):
            b.release()
        self.assertEqual(os.sched_getaffinity(0), self.block)

    def test_another_sigterm_handler_is_left_alone(self) -> None:
        import signal

        before = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, before)

        def mine(signum: int, frame: object) -> None:
            return None

        signal.signal(signal.SIGTERM, mine)
        b = self.burst().start()
        self.assertIs(signal.getsignal(signal.SIGTERM), mine)
        with patch.object(FL, "read_session_raw", lambda: dict(self.session)):
            b.release()
        self.assertIs(signal.getsignal(signal.SIGTERM), mine)

    def test_a_verb_that_raises_still_releases_the_hold(self) -> None:
        b = self.burst().start()
        self.assertTrue(b.on)
        st = FL.Settle.__new__(FL.Settle)
        st.s, st.burst, st.t_arm, st.t_armed = self.session, b, 0.0, 0.0

        def boom(self: object, out: object, **k: object) -> None:
            raise RuntimeError("settle failed")

        with (
            patch.object(FL.Settle, "_finish", boom),
            patch.object(FL, "read_session_raw", lambda: dict(self.session)),
            self.assertRaises(RuntimeError),
        ):
            st.finish({"ok": True})
        self.assertFalse(b.on)
        self.assertEqual(os.sched_getaffinity(0), self.block)


@unittest.skipIf(len(ALLOWED) < 2, "needs two allowed CPUs")
class LaunchBoostTest(unittest.TestCase):
    def setUp(self) -> None:
        self.orig = os.sched_getaffinity(0)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.unit = Path(tmp.name)
        (self.unit / "cgroup.procs").write_text(f"{os.getpid()}\n")
        self.block = {ALLOWED[0]}
        os.sched_setaffinity(0, self.block)
        self.stored: dict[str, Any] = {"id": "s1", "cpus": sorted(self.block)}
        for p in (
            patch.object(
                FL, "host_cpus", lambda: sorted(self.block)
            ),  # the supervisor itself is pinned to the block
            patch.object(FL, "_unit_cgroup_dir", lambda x: self.unit),
            patch.object(FL, "read_session_raw", lambda: dict(self.stored)),
        ):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self) -> None:
        os.sched_setaffinity(0, self.orig)

    def boost(
        self, mode: str = "auto", cpus: list[int] | None = None
    ) -> "FL.LaunchBoost":
        cpus = sorted(self.block) if cpus is None else cpus
        budget = {"mode": mode, "host": FL.cpu_text(ALLOWED)}
        return FL.LaunchBoost(
            {"id": "s1", "cpus": cpus, "cpu_budget": budget, "run": str(self.unit)}
        )

    def test_the_launch_runs_on_every_cpu_and_ends_on_the_block(self) -> None:
        b = self.boost()
        self.assertTrue(b.tick())
        self.assertEqual(os.sched_getaffinity(0), set(ALLOWED))
        b.end()
        self.assertEqual(os.sched_getaffinity(0), self.block)
        self.assertFalse(b.tick())
        self.assertEqual(os.sched_getaffinity(0), self.block)

    def test_ends_on_the_block_the_core_moved_it_to_meanwhile(self) -> None:
        b = self.boost()
        b.tick()
        self.stored["cpus"] = [ALLOWED[1]]
        b.end()
        self.assertEqual(os.sched_getaffinity(0), {ALLOWED[1]})

    def test_a_launch_that_never_ends_gets_its_block_back(self) -> None:
        b = self.boost()
        b.tick()
        b.until = 0.0
        self.assertFalse(b.tick())
        self.assertEqual(os.sched_getaffinity(0), self.block)

    def test_only_an_auto_block_smaller_than_the_host_is_boosted(self) -> None:
        for b in (
            self.boost("count"),
            self.boost("list"),
            self.boost(cpus=ALLOWED),
            self.boost(cpus=[]),
            FL.LaunchBoost({"id": "s1"}),
        ):
            self.assertFalse(b.tick())
        self.assertEqual(os.sched_getaffinity(0), self.block)

    def test_darlingserver_keeps_the_block(self) -> None:
        comm = Path("/proc/self/comm").read_text().strip()
        with patch.object(FL.LaunchBoost, "KEEP", (comm,)):
            self.assertTrue(self.boost().tick())
        self.assertEqual(os.sched_getaffinity(0), self.block)


class SwitchTest(unittest.TestCase):
    """the hold is off unless the admin or a direct run opts in"""

    def switch(self, file_text: str | None, **env: str) -> bool:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cpu-burst"
            if file_text is not None:
                path.write_text(file_text)
            clean = {k: v for k, v in os.environ.items() if k != "FROSTLINE_CPU_BURST"}
            clean.update(env)
            with (
                patch.object(FL, "CPU_BURST_FILE", path),
                patch.dict(os.environ, clean, clear=True),
            ):
                return FL.cpu_burst_enabled()

    def test_off_by_default(self) -> None:
        self.assertFalse(self.switch(None))

    def test_the_admin_file_turns_it_on(self) -> None:
        self.assertTrue(self.switch("1\n"))

    def test_any_other_file_content_is_off(self) -> None:
        self.assertFalse(self.switch("0"))
        self.assertFalse(self.switch("yes"))
        self.assertFalse(self.switch(""))

    def test_the_environment_beats_the_file(self) -> None:
        self.assertTrue(self.switch(None, FROSTLINE_CPU_BURST="1"))
        self.assertFalse(self.switch("1", FROSTLINE_CPU_BURST="0"))

    def test_a_link_is_not_followed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            real, link = Path(tmp) / "real", Path(tmp) / "cpu-burst"
            real.write_text("1")
            link.symlink_to(real)
            clean = {k: v for k, v in os.environ.items() if k != "FROSTLINE_CPU_BURST"}
            with (
                patch.object(FL, "CPU_BURST_FILE", link),
                patch.dict(os.environ, clean, clear=True),
            ):
                self.assertFalse(FL.cpu_burst_enabled())

    def test_a_fifo_does_not_block_the_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fifo = Path(tmp) / "cpu-burst"
            os.mkfifo(fifo)
            clean = {k: v for k, v in os.environ.items() if k != "FROSTLINE_CPU_BURST"}
            with (
                patch.object(FL, "CPU_BURST_FILE", fifo),
                patch.dict(os.environ, clean, clear=True),
            ):
                self.assertFalse(
                    FL.cpu_burst_enabled()
                )  # returns at once: nothing was written

    def test_only_the_first_eight_bytes_are_read(self) -> None:
        self.assertTrue(
            self.switch("1" + " " * 7 + "0"),
            "what follows the first 8 bytes is not read",
        )
        self.assertFalse(
            self.switch(" " * 9 + "1"), "a 1 after the first 8 bytes is not read"
        )


def _node(label: str, y: float, **extra: object) -> dict[str, object]:
    return {
        "i": 1,
        "p": -1,
        "label": label,
        "cls": "UIButton",
        "c": [200, y],
        "f": [0, y - 10, 400, 20],
        "button": True,
        "vis": True,
        **extra,
    }


class TapTextReadyTest(unittest.TestCase):
    """`tap --text` waits for a quiet screen before it taps (the flow's tap-ready rule), unless the target is transient"""

    def run_tap(
        self,
        trees: list[list[dict[str, object]]],
        ready: dict[str, object],
        label: str = "Log In",
        **env: str,
    ) -> dict[str, Any]:
        sent: list[object] = []
        reads = iter(trees)
        calls = {"ready": 0, "tree": 0}

        def get_tree(s: object) -> dict[str, object]:
            calls["tree"] += 1
            return {"nodes": next(reads)}

        def ready_to_tap(s: object, timeout: float) -> dict[str, object]:
            calls["ready"] += 1
            return ready

        def send_plan(s: object, plan: object) -> tuple[int, dict[str, object]]:
            sent.append(plan)
            return 1, {"status": "done"}

        args = argparse.Namespace(
            text=label, contains=False, index=None, hold_ms=0, wait=0
        )
        with (
            patch.object(FL, "live_session", lambda: {"id": "s1"}),
            patch.object(FL, "session_time_scale", lambda s: 1),
            patch.object(FL, "get_tree", get_tree),
            patch.object(FL, "_ready_to_tap", ready_to_tap),
            patch.object(FL, "send_plan", send_plan),
            patch.object(FL, "plan_tap", lambda x, y, hold: (x, y)),
            patch.dict(os.environ, env),
        ):
            self.calls, self.sent = calls, sent
            out = FL.cmd_tap_text(args)
        return out

    def test_a_quiet_screen_taps_at_once(self) -> None:
        out = self.run_tap([[_node("Log In", 800)]], {"waited": False})
        self.assertEqual((self.calls["ready"], self.calls["tree"]), (1, 1))
        self.assertEqual(self.sent, [(200, 800)])
        self.assertTrue(out["ok"])

    def test_after_a_wait_the_target_is_read_again(self) -> None:
        self.run_tap(
            [[_node("Log In", 800)], [_node("Log In", 760)]],
            {"waited": True, "wait_s": 0.4},
        )
        self.assertEqual(self.calls["tree"], 2)
        self.assertEqual(
            self.sent,
            [(200, 760)],
            "the tap goes where the target is after the screen settled",
        )

    def test_a_target_that_vanished_while_waiting_is_not_tapped_at_its_old_place(
        self,
    ) -> None:
        with patch.object(FL, "ocr_frame", lambda s: {"lines": [], "ms": 1}):
            with self.assertRaises(FL.Fail) as caught:
                self.run_tap(
                    [[_node("Log In", 800)], [_node("Sign Up", 700)]],
                    {"waited": True, "quiet": True},
                )
        self.assertEqual(caught.exception.kind, "not-found")
        self.assertEqual(
            self.sent, [], "no tap went to the position the target had before the wait"
        )

    def test_a_target_that_vanished_is_found_again_by_ocr_when_the_flow_would_find_it(
        self,
    ) -> None:
        ocr = {
            "lines": [
                {
                    "text": "Log In",
                    "c": [201, 798],
                    "box": [1, 2, 3, 4],
                    "how": "ocr",
                    "conf": 0.9,
                }
            ],
            "ms": 1,
        }
        import frostline_ocr

        with (
            patch.object(FL, "ocr_frame", lambda s: ocr),
            patch.object(
                frostline_ocr, "find", lambda lines, text, contains: [dict(lines[0])]
            ),
        ):
            out = self.run_tap(
                [[_node("Log In", 800)], [_node("Sign Up", 700)]],
                {"waited": True, "quiet": True},
            )
        self.assertEqual(out["via"], "ocr")

    def test_a_wait_is_in_the_reply(self) -> None:
        out = self.run_tap(
            [[_node("Log In", 800)], [_node("Log In", 790)]],
            {"waited": True, "wait_s": 0.4, "quiet": True, "last_present_s": 0.1},
        )
        self.assertEqual(
            out["ready"],
            {"waited": True, "wait_s": 0.4, "quiet": True, "last_present_s": 0.1},
        )
        self.assertNotIn("next", out)

    def test_a_screen_that_never_went_quiet_says_how_to_stop_waiting(self) -> None:
        out = self.run_tap(
            [[_node("Log In", 800)], [_node("Log In", 790)]],
            {"waited": True, "wait_s": 2.0, "quiet": False},
        )
        self.assertFalse(out["ready"]["quiet"])
        self.assertIn("FROSTLINE_TAP_READY=0", out["next"].said()["hint"])
        self.assertTrue(out["ok"], "the tap still went")

    def test_no_wait_no_ready_key(self) -> None:
        out = self.run_tap([[_node("Log In", 800)]], {"waited": False})
        self.assertNotIn("ready", out)
        self.assertNotIn("next", out)

    def test_a_snackbar_or_toast_is_tapped_as_soon_as_it_is_there(self) -> None:
        for cls in ("RCTSnackbarView", "UIToastLabel"):
            self.run_tap(
                [[_node("Undo", 700, cls=cls)]], {"waited": True}, label="Undo"
            )
            self.assertEqual(self.calls["ready"], 0, cls)

    def test_the_armed_settle_is_rebased_after_a_wait(self) -> None:
        rebased: list[object] = []
        with patch.object(
            FL, "rebase_armed_settle", lambda s, nodes: rebased.append(nodes)
        ):
            self.run_tap(
                [[_node("Log In", 800)], [_node("Log In", 790)]],
                {"waited": True, "quiet": True},
            )
        self.assertEqual(len(rebased), 1)
        with patch.object(
            FL, "rebase_armed_settle", lambda s, nodes: rebased.append(nodes)
        ):
            self.run_tap([[_node("Log In", 800)]], {"waited": False})
        self.assertEqual(len(rebased), 1, "no wait, no rebase")

    def test_the_armed_settle_is_rebased_when_the_target_vanished_too(self) -> None:
        rebased: list[object] = []
        gone_tree = [_node("Sign Up", 700)]
        with (
            patch.object(FL, "ocr_frame", lambda s: {"lines": [], "ms": 1}),
            patch.object(
                FL, "rebase_armed_settle", lambda s, nodes: rebased.append(nodes)
            ),
            self.assertRaises(FL.Fail),
        ):
            self.run_tap(
                [[_node("Log In", 800)], gone_tree], {"waited": True, "quiet": True}
            )
        self.assertEqual(
            rebased,
            [gone_tree],
            "the OCR fallback is measured from the screen after the wait",
        )

    def test_the_kill_switch_skips_the_rule(self) -> None:
        self.run_tap(
            [[_node("Log In", 800)]], {"waited": False}, FROSTLINE_TAP_READY="0"
        )
        self.assertEqual(self.calls["ready"], 0)

    def test_an_edit_menu_item_is_tapped_as_soon_as_it_is_there(self) -> None:
        label = sorted(FL.EDIT_MENU_LABELS)[0]
        self.run_tap([[_node(label, 300)]], {"waited": True}, label=label)
        self.assertEqual(self.calls["ready"], 0)


if __name__ == "__main__":
    unittest.main()
