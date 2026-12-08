"""The lab tree stops its own launch (lab_down.py), and the box service's `down` step cannot (canary 11-29, head c417a81f5: the
warm session's supervisor watched the lab tree's state folder, a stop's `ask` wrote the stop file into the installed one, and
`down` timed out after 240 s while the launch ran on to its 15 minute bound).

The sequence here is the real one: a supervisor process (the command line `supervisor_alive` judges) watches the stop file in
the tree's state folder, records `ended` in the session store and exits; the stop phases and lab_down run the CLI's own code. Only
the host effects that need root or a device are replaced."""

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TOOLS), str(TESTS)]
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
import frostline_core as core  # noqa: E402
import lab_down  # noqa: E402
import session_store_fake as SSF  # noqa: E402
from frostline_commands import lifecycle  # noqa: E402
from frostline_commands.host import Host  # noqa: E402

SID = "canary-warm-1795973331"

# The lab supervisor: the stop file of ITS state folder ends it; it records the end itself, as `_supervise_end` does.
SUPERVISOR = """
import sys, time
from pathlib import Path
tools, tests, sid, stop = sys.argv[1], sys.argv[2], sys.argv[5], Path(sys.argv[6])
sys.path[:0] = [tools, tests]
import session_store_fake
import frostline_sessions as SS
Path(str(stop) + '.watching').touch()
end = time.time() + float(sys.argv[7])
while not stop.exists():
    if time.time() > end:
        sys.exit(3)
    time.sleep(0.02)
SS.merge('@solo', {'id': sid, 'state': 'ended', 'ended': time.time(), 'reason': 'down'}, ('state', 'ended', 'reason'))
"""

# the host effects of a teardown that need root, a device or a built tree
EFFECTS: dict[str, object] = {
    "stop_execs": lambda **kw: [],
    "app_pid": lambda s: None,
    "_keep_audio": lambda s: None,
    "own_app_run": lambda s: None,
    "_drop_launch_secrets": lambda s: None,
    "_sweep_launch_secrets": lambda: None,
    "killrun": lambda s, sig, **kw: [],
    "shutdown_resources": lambda s, left=None: {"cleanup_verified": True},
    "run_doctor": lambda s: None,
    "_learn_services_at_down": lambda s, alive: None,
    "_trace_abort": lambda s: None,
    "_cache_reorder_kick": lambda: None,
}


@contextlib.contextmanager
def lab_tree(
    lifetime: float = 30.0,
) -> Generator[tuple[Path, "subprocess.Popen[bytes]", SSF.FakeSessions]]:
    """a lab tree (run folder, state folder) with a live launch: its record in the store, its supervisor running"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state, runs = root / "frostline-agent", root / "stack/runs"
        state.mkdir()
        (runs / SID).mkdir(parents=True)
        shared = str(root / "sessions.json")
        tree = {"INSTALLED": False, "STATE": state, "RUNS": runs, "DEVICE": None}
        with (
            mock.patch.dict(os.environ, {"FL_FAKE_SESSIONS": shared}),
            mock.patch.dict(vars(core), {**tree, **EFFECTS}),
            mock.patch("frostline_sessions.scan", lambda: []),
        ):
            stop = state / ("stop-" + SID)
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    SUPERVISOR,
                    str(TOOLS),
                    str(TESTS),
                    "frostline.py",
                    "_supervise",
                    SID,
                    str(stop),
                    str(lifetime),
                ]
            )
            try:
                SSF.STORE.put(
                    "@solo",
                    {
                        "id": SID,
                        "state": "ready",
                        "run": str(runs / SID),
                        "t_up": time.time(),
                        "supervisor_pid": proc.pid,
                        "supervisor_ino": core.SS.pidfs_inode(proc.pid),
                    },
                )
                end = time.monotonic() + 20
                while not Path(str(stop) + ".watching").exists():
                    assert proc.poll() is None and time.monotonic() < end
                    time.sleep(0.02)
                yield root, proc, SSF.STORE
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=10)


def recorded(store: SSF.FakeSessions) -> dict[str, Any]:
    return store.get("@solo") or {}


def host() -> Host:
    return Host(vars(core), entry_file=core.CLI_FILE)


class LabDownTests(unittest.TestCase):
    def test_the_box_services_step_does_not_reach_a_lab_launch_and_the_trees_stop_ends_it(
        self,
    ) -> None:
        with lab_tree() as (root, proc, store):
            installed = root / "var-lib-frostline/frostline-agent"
            installed.mkdir(parents=True)
            # what `down` served by the core did: the same record, the step run on the installed state folder
            with mock.patch.multiple(core, INSTALLED=True, STATE=installed):
                step = argparse.Namespace(
                    phase="ask", sid=SID, session=SID, started_before=None, unclaimed=False, timeout=240, no_refill=False, wait=False,
                    why=None, message=None, execs=None, audio=None, alive_at_down=False, pool_epoch=None, prefixes="[]", meant="[]",
                    started=0.0, finish_by=0.0,
                )  # fmt: skip
                asked: Any = lifecycle.down_step(step, host())
            self.assertEqual(asked["session"]["id"], SID)
            self.assertTrue((installed / ("stop-" + SID)).exists())
            time.sleep(0.5)
            self.assertIsNone(proc.poll(), "the lab supervisor never saw that request")
            self.assertEqual(recorded(store)["state"], "ready")

            out = lab_down.stop(host(), SID, timeout=20)

            self.assertEqual(proc.wait(timeout=10), 0)
            self.assertEqual(
                (out["ok"], out["session"], out["state"]), (True, SID, "ended")
            )
            self.assertEqual(out["leftover"], [])
            self.assertEqual(recorded(store)["state"], "ended")

    def test_a_bare_stop_ends_the_trees_launch_then_has_nothing_left(self) -> None:
        with lab_tree() as (_, proc, _store):
            self.assertTrue(lab_down.stop(host(), None, timeout=20)["ok"])
            self.assertEqual(proc.wait(timeout=10), 0)
            with mock.patch.object(core, "reap_dead_session", lambda s: ([], [], [])):
                again = lab_down.stop(host(), None, timeout=20)
            self.assertEqual((again["ok"], again["already"]), (True, True))

    def test_another_session_than_the_one_named_is_left_alone(self) -> None:
        with lab_tree() as (root, proc, _):
            out = lab_down.stop(host(), "an-earlier-session", timeout=2)
            self.assertEqual(
                (out["ok"], out["already"], out["current"]), (True, True, SID)
            )
            self.assertIsNone(proc.poll())
            self.assertFalse((root / "frostline-agent" / ("stop-" + SID)).exists())

    def test_a_session_of_another_tree_or_of_the_box_service_is_left_alone(
        self,
    ) -> None:
        with lab_tree() as (root, proc, store):
            foreign = {**recorded(store), "run": "/var/lib/frostline/runs/" + SID}
            store.put("@solo", foreign)
            out = lab_down.stop(host(), None, timeout=2)
            self.assertEqual(out["message"], "nothing of this tree to stop")
            self.assertIsNone(proc.poll())
            self.assertFalse((root / "frostline-agent" / ("stop-" + SID)).exists())

    def test_nothing_up_is_a_success(self) -> None:
        with lab_tree() as (_, _, store):
            store.docs.clear()
            Path(os.environ["FL_FAKE_SESSIONS"]).unlink(missing_ok=True)
            self.assertTrue(lab_down.stop(host(), None)["ok"])

    def test_a_supervisor_that_never_ends_is_a_failed_stop(self) -> None:
        with lab_tree() as (root, proc, _):
            (root / "elsewhere").mkdir()
            with mock.patch.object(core, "STATE", root / "elsewhere"):
                out = lab_down.stop(host(), SID, timeout=0.6)
            self.assertEqual((out["ok"], out["error"]), (False, "timeout"))
            self.assertEqual(out["supervisor_pid"], proc.pid)

    def test_an_installed_kit_is_refused_before_anything_is_read(self) -> None:
        with mock.patch.object(core, "INSTALLED", True):
            with mock.patch.object(core, "read_session") as read:
                out = lab_down.stop(host(), None)
        self.assertEqual((out["ok"], out["error"]), (False, "usage"))
        read.assert_not_called()

    def test_the_script_answers_one_json_line_and_exits_by_it(self) -> None:
        with lab_tree() as (_, proc, _):
            printed = io.StringIO()
            with contextlib.redirect_stdout(printed):
                code = lab_down.main(["--session", SID])
            answer = json.loads(printed.getvalue().strip().splitlines()[-1])
            self.assertEqual(
                (code, answer["cmd"], answer["ok"]), (0, "lab-down", True), answer
            )
            self.assertEqual(proc.wait(timeout=10), 0)
        with (
            mock.patch.object(core, "INSTALLED", True),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(lab_down.main([]), 1)

    def test_a_teardown_that_cannot_be_verified_fails_with_the_clis_reason(
        self,
    ) -> None:
        def refuse(s: object, sig: object, **kw: object) -> list[str]:
            raise core.Fail("cleanup-failed", "launch cleanup could not be verified")

        with lab_tree() as (_, _, store):
            with mock.patch.object(core, "reap_leftovers", lambda s: refuse(s, None)):
                with contextlib.redirect_stdout(io.StringIO()) as printed:
                    code = lab_down.main(["--session", SID])
        answer = json.loads(printed.getvalue().strip().splitlines()[-1])
        self.assertEqual((code, answer["error"]), (1, "cleanup-failed"))


if __name__ == "__main__":
    unittest.main()
