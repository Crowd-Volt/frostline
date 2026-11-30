"""REVIEW-1787 B1 (the reviewer's probes, now regression tests): the stop requests of `_runtime down` are the core's own. Nobody can run them, and
what they do is bounded by the store and by the caller it runs as, never by a word the caller chose.

Run: cd canon/stack/tools && python3 -m unittest tests.test_review1787_down_step"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "tests"))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
import frostline_users as USERS  # noqa: E402
from frostline_commands import lifecycle  # noqa: E402
from test_down_step import _args, _host, _projection  # noqa: E402


def _cli(
    *argv: str, step: bool, state: str, request: dict | None = None
) -> subprocess.CompletedProcess[str]:
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("SUDO_", "FROSTLINE_"))
    }
    env.update(FROSTLINE_HOME=str(TOOLS.parent), FROSTLINE_STATE=state)
    if step:
        env["FROSTLINE_CORE_STEP"] = "1"
    return subprocess.run(
        [sys.executable, "-B", str(TOOLS / "frostline.py"), *argv],
        input=json.dumps(request) if request is not None else "",
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def _stop(method: str, **spec: object) -> dict:
    return {"v": 1, "method": method, "spec": spec}


class NobodyRunsTheStep(unittest.TestCase):
    def test_the_hidden_check_no_longer_lets_a_member_type_it(self) -> None:
        with mock.patch.object(USERS, "is_admin", return_value=False):
            self.assertIsNotNone(USERS.hidden_check("_runtime", "alice"))
        self.assertNotIn("_runtime", USERS.MEMBER_HIDDEN)

    def test_the_cli_refuses_it_without_the_cores_marker_whoever_calls(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            for argv, request in (
                (["_runtime", "down"], _stop("stop.begin", timeout=1)),
                (["_runtime", "down"], _stop("stop.all-begin")),
                (
                    ["--device", "d1", "_runtime", "down"],
                    _stop("stop.finish", sid="x", started=1, finish_by=2, timeout=1),
                ),
                (
                    ["--device", "d1", "_runtime", "down"],
                    _stop("stop.ask", sid="x", why="-x", timeout=1),
                ),
            ):
                out = _cli(*argv, step=False, state=state, request=request)
                self.assertEqual(out.returncode, 2, (argv, out.stdout, out.stderr))
                answer = json.loads(out.stdout.strip().splitlines()[-1])
                self.assertEqual(
                    (answer["error"], answer["message"]),
                    ("usage", "unknown command _runtime"),
                    argv,
                )

    def test_the_entry_point_itself_refuses_when_the_marker_was_not_there(self) -> None:
        import io

        import frostline_core as core

        with (
            mock.patch.object(core, "CORE_STEP", False),
            mock.patch.object(
                sys, "stdin", io.StringIO(json.dumps(_stop("stop.begin", timeout=1)))
            ),
            self.assertRaises(core.Fail) as raised,
        ):
            core.cmd_runtime(_args("begin", serves="down"))
        self.assertEqual(raised.exception.kind, "usage")

    def test_the_marker_is_not_passed_on_to_what_the_step_starts(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            out = _cli("--device", "d1", "_runtime", "bogus", step=True, state=state)
        self.assertNotEqual(
            out.returncode, 0
        )  # past the marker check: the parser says what is wrong, not "unknown command"
        self.assertNotIn("unknown command _runtime", out.stdout + out.stderr)

    def test_it_takes_no_record_and_no_scope_from_the_caller(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            for flag in ("record", "member", "team", "superseded_by"):
                out = _cli(
                    "--device",
                    "d1",
                    "_runtime",
                    "down",
                    step=True,
                    state=state,
                    request=_stop(
                        "stop.finish",
                        sid="s",
                        started=1,
                        finish_by=2,
                        timeout=1,
                        **{flag: "x"},
                    ),
                )
                self.assertNotEqual(out.returncode, 0, flag)
                self.assertIn(
                    "is not asked with those fields", out.stdout + out.stderr, flag
                )


class TheStepActsOnTheStoresRecordOnly(unittest.TestCase):
    def test_finish_never_acts_on_a_record_the_caller_wrote(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            alice = {
                "id": "a-own",
                "state": "ready",
                "prefix": d + "/devices/alice1/dn-aaaa/p",
            }
            host = _host(Path(d), alice)
            host.reap_leftovers.return_value = ([], [])
            host.shutdown_resources.return_value = {"cleanup_verified": True}
            host._comm.return_value = None
            victim = Path(d) / "core-store.sqlite"
            victim.write_text("the core's database")
            forged = {
                "id": "b-bob",
                "prefix": d + "/devices/bob1/dn-bbbb/p",
                "secrets": {"file": str(victim)},
                "run": d,
            }
            with mock.patch("os.listdir", return_value=[]):
                # the step has no way to be handed a record: the forged one has nowhere to go
                self.assertNotIn("record", vars(_args("finish")))
                self.assertEqual(forged["id"], "b-bob")
                out = lifecycle.down_step(_args("finish", sid="a-own"), host)
            self.assertEqual(out["session"], "a-own")
            self.assertEqual(
                host.killrun.call_args.args[0]["id"], "a-own"
            )  # the device's own record, from the store
            self.assertTrue(victim.exists())

    def test_finish_of_another_session_than_the_devices_reads_only_a_record_the_core_wrote(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            state = Path(d)
            host = _host(state, {"id": "a-own", "state": "ready"})
            host.reap_leftovers.return_value = ([], [])
            host.shutdown_resources.return_value = {"cleanup_verified": True}
            host._comm.return_value = None
            victim = state / "core-store.sqlite"
            victim.write_text("the core's database")
            # bob's session on bob's device: not this device's record, and no record this device may name
            _projection(
                state,
                "b-bob",
                {
                    "device": "bob1",
                    "state": "ready",
                    "prefix": d + "/devices/bob1/dn-bbbb/p",
                },
            )
            for sid, why in (
                ("b-bob", "another device's"),
                ("../b-bob", "a path"),
                ("a/../../b-bob", "a path"),
                ("", "none"),
                ("nope", "no run folder"),
            ):
                host.reset_mock()
                host.read_session.return_value = {"id": "a-own", "state": "ready"}
                host.Fail = RuntimeError
                with mock.patch("os.listdir", return_value=[]):
                    out = lifecycle.down_step(_args("finish", sid=sid), host)
                host.killrun.assert_not_called()
                host._drop_launch_secrets.assert_not_called()
                host.run_doctor.assert_not_called()
                self.assertEqual(
                    (out["already"], out["superseded_by"]), (True, "a-own"), why
                )
            self.assertTrue(victim.exists())

    def test_a_run_folders_copy_is_read_only_as_the_core_wrote_it(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            state = Path(d)
            host = _host(state, None)
            doc = _projection(state, "s1", {"state": "ended"})
            run = state / "runs" / "s1"
            self.assertEqual(lifecycle._stopped_record(host, "s1"), doc)
            elsewhere = state / "elsewhere.json"
            elsewhere.write_text(json.dumps(doc))
            link = run / "session.json"
            link.unlink()
            link.symlink_to(elsewhere)  # a link in its place
            self.assertIsNone(lifecycle._stopped_record(host, "s1"))
            link.unlink()
            elsewhere.replace(link)
            os.chmod(link, 0o666)  # writable by anyone
            self.assertIsNone(lifecycle._stopped_record(host, "s1"))
            os.chmod(link, 0o644)
            os.chmod(run, 0o775)  # a folder others write into
            self.assertIsNone(lifecycle._stopped_record(host, "s1"))
            os.chmod(run, 0o755)
            self.assertEqual(lifecycle._stopped_record(host, "s1"), doc)
            for wrong in (
                {"id": "s2"},
                {"run": "/elsewhere"},
                {"device": "bob1"},
            ):  # names another session, run or device
                link.write_text(json.dumps({**doc, **wrong}))
                self.assertIsNone(lifecycle._stopped_record(host, "s1"), wrong)
            link.write_text("x" * ((1 << 18) + 1))
            self.assertIsNone(lifecycle._stopped_record(host, "s1"))
            link.write_text("not json")
            self.assertIsNone(lifecycle._stopped_record(host, "s1"))
            run.rename(state / "runs" / "moved")
            (state / "runs" / "s1").symlink_to(
                state / "runs" / "moved"
            )  # the run folder behind a link
            self.assertIsNone(lifecycle._stopped_record(host, "s1"))


class EveryPhaseActsOnTheDevicesOwnRecordOnly(unittest.TestCase):
    """forged --sid, --session and --message on each phase: the record acted on is the device's own, or nothing"""

    def _host(self, d: str) -> mock.MagicMock:
        host = _host(
            Path(d), {"id": "a-own", "state": "ready", "run": d + "/runs/a-own"}
        )
        host.Fail = _NoSession
        return host

    def test_ask_of_someone_elses_session_stops_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            host = self._host(d)
            out = lifecycle.down_step(_args("ask", sid="b-bob"), host)
            self.assertEqual(out, {"changed": True, "current": "a-own"})
            host.stop_execs.assert_not_called()
            self.assertEqual(list(Path(d).glob("stop-*")), [])

    def test_reap_and_finish_of_someone_elses_session_are_no_session_or_nothing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            host = self._host(d)
            with self.assertRaises(_NoSession):
                lifecycle.down_step(_args("reap", sid="b-bob"), host)
            host.reap_dead_session.assert_not_called()
            host.killrun.assert_not_called()

    def test_refuse_notes_only_in_the_devices_own_run(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            host = self._host(d)
            lifecycle.down_step(_args("refuse", session="b-bob", message="x"), host)
            self.assertEqual(host.note_stop.call_args.args[0]["id"], "a-own")


class _NoSession(Exception):
    pass


class TheScopeIsTheCallers(unittest.TestCase):
    def test_all_begin_of_a_member_withdraws_only_her_own_refills(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            host = _host(Path(d), None)
            host._pool_withdraw_all.return_value = ["alice1"]
            out = lifecycle.down_step(
                _args("all-begin"), host
            )  # there is no --member to leave out
        host._pool_withdraw_all.assert_called_once_with(True)
        self.assertEqual(out["withdrawn"], ["alice1"])

    def test_all_end_of_a_member_names_no_one_elses_leftover(self) -> None:
        sessions = mock.MagicMock()
        sessions.live.return_value = []
        sessions.scan.return_value = []
        sessions.ps.return_value = {"leftover": [{"prefix": "/bobs", "pids": [9]}]}
        host = _host(Path("/nonexistent"), None)  # a member of a shared box
        host._release_stale_stable_roots.return_value = []
        with mock.patch.dict(sys.modules, {"frostline_sessions": sessions}):
            out = lifecycle.down_step(
                _args("all-end"), host
            )  # there is no --team to leave out
        self.assertEqual(out["others"], [])
        sessions.ps.assert_not_called()


if __name__ == "__main__":
    unittest.main()
