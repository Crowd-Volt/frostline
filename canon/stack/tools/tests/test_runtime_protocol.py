"""The runtime protocol (`_runtime up|relaunch|down`, lifecycle.serve): every request the Go core sends (adapters/pyruntime) is
accepted, reaches the step it names with the values it carries, and nothing else is.

Run: cd canon/stack/tools && python3 -m unittest tests.test_runtime_protocol"""

import argparse
import io
import json
import os
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
import frostline_core as F  # noqa: E402
from frostline_commands import lifecycle  # noqa: E402


def host(**kw: object) -> mock.MagicMock:
    h = mock.MagicMock()
    h.Fail, h.CORE_STEP, h.GATED, h.SOLO = F.Fail, True, False, False
    h.parser = F.parser
    for key, value in kw.items():
        setattr(h, key, value)
    return h


def ask(
    serves: str, method: str, spec: dict, **kw: object
) -> tuple[Any, mock.MagicMock]:
    h = host(**kw)
    out = lifecycle.serve(
        argparse.Namespace(serves=serves),
        h,
        io.StringIO(json.dumps({"v": 1, "method": method, "spec": spec})),
    )
    return out, h


class Stops(unittest.TestCase):
    """a stop asks the runtime nothing (L5): the core does the stop, and starts `_cache-kick --after-down` after a clean one's
    answer; every stop request, whatever the runtime verb it is sent to, is refused"""

    BASE = {
        "timeout": 240,
        "why": "test",
        "session": "s1",
        "started_before": 1.5,
        "unclaimed": True,
        "no_refill": True,
        "wait": True,
    }

    def test_a_request_of_another_verb_or_with_a_field_of_no_stop_is_refused(
        self,
    ) -> None:
        for serves, method, spec in (
            ("up", "stop.kick", {**self.BASE, "sid": "s1"}),
            ("down", "stop.kick", {**self.BASE, "sid": "s1"}),
            ("down", "boot.launch", {}),
            ("down", "stop.begin", self.BASE),
            ("down", "stop.end", {}),
            ("down", "stop.refuse", {**self.BASE, "message": "not that one"}),
            ("down", "stop.ask", {**self.BASE, "sid": "s1"}),
            ("down", "stop.kick", {**self.BASE, "sid": "s1", "record": {}}),
            ("down", "stop.kick", {**self.BASE, "sid": "s1", "member": "x"}),
            # the teardown and its tail are the core's (adapters/hostfacts.Stopper): no runtime request reaches the lab route's own
            ("down", "stop.reap", {**self.BASE, "sid": "s1"}),
            ("down", "stop.tail", {**self.BASE, "sid": "s1"}),
            ("down", "stop.kick", {**self.BASE, "sid": "s1", "pool_epoch": 4}),
            ("down", "stop.finish", {**self.BASE, "sid": "s1", "execs": [{"pid": 9}]}),
        ):
            with self.subTest(method=method, spec=spec), self.assertRaises(F.Fail):
                ask(serves, method, spec)


class Boots(unittest.TestCase):
    def test_a_launch_is_its_words_its_path_and_its_secrets(self) -> None:
        launched = {
            "session": "s1",
            "device": "d",
            "pid": 7,
            "wait_s": 1.0,
            "standby": False,
        }
        with mock.patch.object(
            lifecycle, "up_step", return_value={"launched": launched}
        ) as step:
            out, _ = ask(
                "up",
                "boot.launch",
                {
                    "words": ["--minutes=10", "--location=-33.86,151.2", "--", "Demo"],
                    "app_path": "/r/x.app",
                },
            )
        ns = step.call_args.args[0]
        self.assertEqual((ns.phase, ns.app_path), ("launch", "/r/x.app"))
        ua = F.parser().parse_args(
            ["up", *json.loads(ns.argv)]
        )  # the words are the `up` they stand for
        self.assertEqual(
            (ua.target, ua.minutes, ua.location), ("Demo", 10, "-33.86,151.2")
        )
        self.assertEqual(out["launch"]["token"]["session"], "s1")
        self.assertEqual(out["launch"]["pid"], 7)

    def test_a_launch_hands_its_claims_token_to_the_record_never_as_a_word(
        self,
    ) -> None:
        token = "0123456789abcdef" * 2
        with mock.patch.object(
            lifecycle, "up_step", return_value={"reply": {"ok": True}}
        ) as step:
            ask("up", "boot.launch", {"words": ["--", "Demo"], "launch": token})
        ns = step.call_args.args[0]
        self.assertEqual((ns.launch, json.loads(ns.argv)), (token, ["--", "Demo"]))
        h = host()
        self.assertEqual(lifecycle._launch_args(h, "up", ns)._launch, token)
        ns.launch = None  # a person's up: its run's record carries no token
        self.assertIsNone(lifecycle._launch_args(h, "up", ns)._launch)
        for launch in ("xyz", 7, token.upper(), token + "0"):
            with self.subTest(launch=launch), self.assertRaises(F.Fail):
                ask("up", "boot.launch", {"words": [], "launch": launch})
        with self.assertRaises(F.Fail):  # only the core hands a launch its token
            ask(
                "up",
                "boot.run",
                {"words": ["x"], "launch": token},
                CORE_STEP=False,
                GATED=True,
            )

    def test_only_the_cores_launch_marks_a_scripts_up_and_the_mark_keeps_the_recipe(
        self,
    ) -> None:
        """SEC-2758 O4: the core marks a script's or an agent's up recipe_read_only on its launch and its settle; the step
        then never replaces the app's saved launch options. A person's up carries no mark; a mark that is not true or false,
        or one a request of the runtime's own sends, is refused"""
        for method, wrap in (
            ("boot.launch", lambda spec: spec),
            ("boot.settle", lambda spec: {"spec": spec, "token": {}, "running": True}),
        ):
            for mark, read_only in ((True, True), (False, False), (None, False)):
                with (
                    self.subTest(method=method, mark=mark),
                    mock.patch.object(
                        lifecycle, "up_step", return_value={"reply": {"ok": True}}
                    ),
                ):
                    spec = {"words": ["--", "Demo"]}
                    if mark is not None:
                        spec["recipe_read_only"] = mark
                    _, h = ask(
                        "up",
                        method,
                        wrap(spec),
                        H=argparse.Namespace(RECIPE_READ_ONLY=False),
                    )
                    self.assertIs(h.H.RECIPE_READ_ONLY, read_only)
        for mark in (1, "true", None, {}):
            with self.subTest(mark=mark), self.assertRaises(F.Fail):
                ask("up", "boot.launch", {"words": [], "recipe_read_only": mark})
        with self.assertRaises(F.Fail):  # only the core marks a launch
            ask(
                "up",
                "boot.run",
                {"words": ["x"], "recipe_read_only": True},
                CORE_STEP=False,
                GATED=True,
            )

    def test_only_the_core_says_that_a_launch_stands_in_for_a_device(self) -> None:
        """its fork, its restart (Go BootSpec.StandsIn): up_effects.localhost_word"""
        for mark in (True, False, None):
            with (
                self.subTest(mark=mark),
                mock.patch.object(
                    lifecycle.up_effects, "begin", return_value={"ok": True}
                ) as begin,
            ):
                spec: dict[str, Any] = {"words": ["--", "Demo"]}
                if mark is not None:
                    spec["stands_in"] = mark
                ask("up", "boot.launch", spec)
                self.assertIs(begin.call_args.args[0]._stands_in, mark is True)
        for mark in (1, "true", None):
            with self.subTest(refused=mark), self.assertRaises(F.Fail):
                ask("up", "boot.launch", {"words": [], "stands_in": mark})
        with self.assertRaises(F.Fail):
            ask(
                "up",
                "boot.run",
                {"words": ["x"], "stands_in": True},
                CORE_STEP=False,
                GATED=True,
            )

    def test_an_early_end_is_answered_whole(self) -> None:
        with mock.patch.object(
            lifecycle, "up_step", return_value={"reply": {"ok": True}}
        ):
            self.assertEqual(
                ask("up", "boot.launch", {"words": []})[0], {"done": {"ok": True}}
            )

    def test_secrets_are_read_once_from_the_request_as_if_from_stdin(self) -> None:
        seen = {}

        def up(ns: argparse.Namespace, _host: object) -> dict:
            seen["words"], seen["stdin"] = json.loads(ns.argv), sys.stdin.read()
            return {"reply": {"ok": True}}

        with (
            mock.patch.object(lifecycle, "up_step", side_effect=up),
            mock.patch.object(sys, "stdin", sys.stdin),
        ):
            out, _ = ask(
                "up",
                "boot.launch",
                {"words": ["--secret-env=A=b"], "secrets": {"b": "never-in-argv"}},
            )
        self.assertEqual(out, {"done": {"ok": True}})
        self.assertEqual(seen["words"][0], "--secrets=-")
        self.assertEqual(json.loads(seen["stdin"]), {"b": "never-in-argv"})
        self.assertNotIn("never-in-argv", json.dumps(seen["words"]))

    def test_a_settle_hands_back_the_token_and_what_the_wait_saw(self) -> None:
        with mock.patch.object(lifecycle, "up_step", return_value={"ok": True}) as step:
            ask(
                "up",
                "boot.settle",
                {
                    "spec": {"words": ["Demo"]},
                    "token": {"session": "s1"},
                    "running": True,
                    "transient": {"orphan_reads": 2},
                },
            )
        ns = step.call_args.args[0]
        self.assertEqual(
            (ns.phase, ns.running, json.loads(ns.carry), json.loads(ns.transient)),
            ("finish", True, {"session": "s1"}, {"orphan_reads": 2}),
        )

    def test_a_relaunch_is_its_words(self) -> None:
        with mock.patch.object(
            lifecycle, "relaunch_step", return_value={"ok": True}
        ) as step:
            ask(
                "relaunch",
                "boot.relaunch",
                {"words": ["--clear-state", "--app=a", "--until=ready"]},
            )
        self.assertEqual(
            json.loads(step.call_args.args[0].argv),
            ["--clear-state", "--app=a", "--until=ready"],
        )
        self.assertEqual(step.call_args.args[0].phase, None)

    def test_the_words_the_core_writes_are_the_grammars_own(self) -> None:
        """Go (adapters/pyruntime launchWords) writes `--` + the field name with dashes, `--from` for from_device, and flags a
        switch only when true: every option of `up` and `relaunch` has the flag that rule gives"""
        for verb in ("up", "relaunch"):
            doc = json.loads((TOOLS / "verbs.json").read_text())["operations"][verb]
            for arg in doc["args"]:
                if not arg["flags"] or arg["name"] in ("help", "app_arg"):
                    continue
                expected = (
                    "--from"
                    if arg["name"] == "from_device"
                    else "--" + arg["name"].replace("_", "-")
                )
                with self.subTest(verb=verb, option=arg["name"]):
                    self.assertIn(expected, arg["flags"])

    def test_what_is_not_a_launch_is_refused(self) -> None:
        for spec in (
            {"words": "x"},
            {"words": [1]},
            {"words": [], "app_path": 7},
            {"words": [], "secrets": {"a": 1}},
            {"words": [], "extra": 1},
            {},
        ):
            with self.subTest(spec=spec), self.assertRaises(F.Fail):
                ask("up", "boot.launch", spec)

    def test_boot_run_takes_only_words_and_only_the_runtimes_own_may_send_it(
        self,
    ) -> None:
        with mock.patch.object(lifecycle, "up_step", return_value={"ok": True}) as step:
            ask(
                "up",
                "boot.run",
                {"words": ["--app", "/x.app"]},
                CORE_STEP=False,
                GATED=True,
            )
        self.assertEqual(
            (step.call_args.args[0].phase, json.loads(step.call_args.args[0].argv)),
            ("run", ["--app", "/x.app"]),
        )
        for spec in ({"words": ["x"], "extra": {"a": "b"}}, {"words": "x"}, {}):
            with self.subTest(spec=spec), self.assertRaises(F.Fail):
                ask("up", "boot.run", spec, CORE_STEP=False, GATED=True)
        with self.assertRaises(
            F.Fail
        ):  # a gated process is not the core: it may start only its own launches
            ask("up", "boot.launch", {"words": []}, CORE_STEP=False, GATED=True)
        with self.assertRaises(F.Fail):
            ask("up", "boot.run", {"words": ["x"]}, CORE_STEP=False, GATED=False)


class State(unittest.TestCase):
    """the read-only questions (`_runtime state`, ports.Reader): each reaches the read it names with the values it carries"""

    def test_each_question_reaches_its_read(self) -> None:
        from frostline_commands import host_reads, status

        h = host()
        with mock.patch.object(status, "extras", return_value={"config": {}}) as extras:
            out, _ = ask("state", "state.status", {})
        self.assertEqual((out, extras.call_count), ({"config": {}}, 1))
        h.require_read.return_value = {"frames": "/f"}
        h.supervisor_alive.return_value = True
        h.app_process.return_value = 77
        out, _ = ask(
            "state",
            "state.app-pid",
            {},
            require_read=h.require_read,
            supervisor_alive=h.supervisor_alive,
            app_process=h.app_process,
            read_session=lambda: {"frames": "/f"},
        )
        self.assertEqual(out, {"app_pid": 77})
        run = mock.MagicMock()
        run.name = "r1"
        out, _ = ask(
            "state",
            "state.run-done",
            {"run": "r1"},
            _run_arg=lambda name: (
                None,
                run,
                "named",
                {"state": "ended", "reason": "down"},
            ),
            supervisor_alive=lambda s: False,
        )
        self.assertEqual(
            out,
            {"done": True, "seen": {"run": "r1", "state": "ended", "cause": "down"}},
        )
        out, _ = ask(
            "state",
            "state.run-done",
            {"run": "r1"},
            _run_arg=lambda name: (None, run, "named", None),
        )
        self.assertEqual(out["stop"]["why"], "no-session-record")
        self.assertEqual(host_reads.STATE_METHODS["state.stats"], {"seconds"})

    def test_the_background_read_counts_an_unclaimed_standby_apart(self) -> None:
        """#3015: an unclaimed warm-pool standby (`_ps` marks its row standby: true, booting or ready) is not a device up for
        `wait --for quiet`; it is counted as a standby. A claimed standby and a plain device are devices up; the host's own are neither."""
        import frostline_sessions as S

        rows = [
            {"device": "p1", "state": "launching", "standby": True},
            {"device": "p2", "state": "standby", "standby": True},
            {"device": "c1", "state": "ready"},
            {"device": "d1", "state": "ready"},
            {"device": "_bg", "state": "ready", "internal": True},
        ]
        with mock.patch.object(S, "ps", return_value={"devices": rows, "leftover": []}):
            out, _ = ask("state", "state.background", {})
        self.assertEqual((out["devices_up"], out["standbys"]), (2, 2))

    def test_a_question_with_a_field_of_no_question_or_no_such_question_is_refused(
        self,
    ) -> None:
        for method, spec in (
            ("state.status", {"x": 1}),
            ("state.app-pid", {"seconds": 1}),
            ("state.stats", {"run": "r"}),
            ("state.stats", {"seconds": "1"}),
            ("state.stats", {"seconds": 0.1}),
            ("state.stats", {"seconds": float("nan")}),
            ("state.run-done", {}),
            ("state.run-done", {"run": 3}),
            ("state.nothing", {}),
            ("boot.launch", {"words": []}),
        ):
            with self.subTest(method=method, spec=spec), self.assertRaises(F.Fail):
                ask("state", method, spec)

    def test_the_way_out_of_a_full_disk_is_the_launch_floors_own(self) -> None:
        asked = []
        passes: list[dict[str, float]] = []
        done: dict[str, object] = {"ran": False, "skipped": "ran 9 s ago"}

        def auto_gc(**bounds: float) -> dict[str, object]:
            passes.append(bounds)
            return done

        def way_out(free: float, need: float) -> tuple[str, str]:
            asked.append((free, need))
            return "Can go: 3.1 GB shared caches no kit uses.", "frostline gc --yes"

        def way(**spec: object) -> dict[str, object]:
            return ask(
                "state",
                "state.way-out",
                spec,
                _way_out=way_out,
                auto_gc=auto_gc,
                _state_free_gb=lambda: free,
            )[0]

        free = 8.6
        out = way(free_gb=8.6, want_gb=12)
        self.assertEqual(asked, [(8.6, 12.0)])
        self.assertEqual(out["cleared"], "")
        self.assertEqual(
            passes, [{"budget_s": 5.0, "join": True}], "a launch's own bound"
        )
        self.assertEqual(out["why"], "Can go: 3.1 GB shared caches no kit uses.")
        self.assertEqual(out["next"], "frostline gc --yes")
        for spec in (
            {},
            {"free_gb": "8", "want_gb": 1},
            {"free_gb": 8, "want_gb": True},
        ):
            with self.subTest(spec=spec), self.assertRaises(F.Fail):
                way(**spec)
        self.assertEqual(len(passes), 1, "a request that is refused clears nothing")
        rows: tuple[tuple[dict[str, object], str], ...] = (
            (
                {"removed_count": 2, "freed_bytes": 5e8},
                "2 old run and launch records (0.5 GB)",
            ),
            ({"removed_count": 0, "freed_bytes": 2e8}, "old logs (0.2 GB)"),
            (
                {"freed_bytes": 0, "session_data": {"removed_count": 3}},
                "the saved data of 3 ended agent sessions",
            ),
        )
        free = 9.1
        for done, said in rows:
            with self.subTest(done=done):
                self.assertEqual(way(free_gb=8.6, want_gb=12)["cleared"], said)
                self.assertEqual(asked[-1], (9.1, 12.0), "the disk is read again")

    def test_room_that_another_pass_made_is_the_calls_too(self) -> None:
        """MEASURED 12-24: refused with 13 GB free, while the records' own pass held the lock: nothing cleared here is not nothing cleared"""
        for skipped, was, free, said in (
            ("another pass is running", 8.6, 11.9, "3.3 GB"),  # not all, but some
            ("ran 0 s ago", 8.6, 13.1, "4.5 GB"),
            ("ran 0 s ago", 11.98, 12.0, "0.0 GB"),  # a little, and it is enough
            ("another pass is running", 8.6, 8.61, ""),
            ("another pass is running", 8.6, 8.0, ""),
            ("another pass is running", 12.1, 12.11, ""),  # refused for files, not GB
        ):
            with self.subTest(skipped=skipped, was=was, free=free):
                out = ask(
                    "state",
                    "state.way-out",
                    {"free_gb": was, "want_gb": 12},
                    _way_out=lambda free, want: (f"{free} of {want}", "gc"),
                    auto_gc=lambda skipped=skipped, **_: {
                        "ran": False,
                        "skipped": skipped,
                    },
                    _state_free_gb=lambda free=free: free,
                )[0]
                self.assertEqual(
                    out["cleared"], said and f"what another clean-up took ({said})"
                )
                self.assertEqual(out["why"], f"{free} of 12.0")

    def test_doctor_takes_no_words(self) -> None:
        with self.assertRaises(F.Fail):
            ask("state", "state.doctor", {"run": "/etc"})

    def test_up_down_and_relaunch_refuse_a_state_question(self) -> None:
        for serves in ("up", "relaunch", "down"):
            with self.subTest(serves=serves), self.assertRaises(F.Fail):
                ask(serves, "state.status", {})


class DeviceSettings(unittest.TestCase):
    """`_runtime device` (ports.DeviceSettings): the core's `device appearance` and `device rotate` reach the runtime's own body
    with the value the request carries; the public CLI no longer runs them in the caller's process."""

    def test_appearance_reaches_its_body_with_the_wait_or_the_default(self) -> None:
        for spec, wait in (
            ({"style": "dark"}, 3.0),
            ({"style": "light", "wait": "2s"}, "2s"),
            ({"style": "dark", "wait": 5}, 5),
        ):
            with self.subTest(spec=spec):
                seen: list[argparse.Namespace] = []
                out, _ = ask(
                    "device",
                    "device.appearance",
                    spec,
                    cmd_appearance=lambda a, seen=seen: seen.append(a) or {"ok": True},
                )
                self.assertEqual(out, {"ok": True})
                self.assertEqual((seen[0].style, seen[0].wait), (spec["style"], wait))

    def test_rotate_reaches_its_body(self) -> None:
        from frostline_commands import input as device_input

        with mock.patch.object(
            device_input, "rotate", return_value={"ok": True, "device": "portrait"}
        ) as rotate:
            out, h = ask("device", "device.rotate", {"orientation": "portrait"})
        self.assertEqual(out["device"], "portrait")
        self.assertEqual(rotate.call_args.args[0].orientation, "portrait")
        self.assertIs(rotate.call_args.args[1], h)

    def test_a_request_of_no_setting_or_with_another_field_is_refused(self) -> None:
        for serves, method, spec in (
            ("device", "device.appearance", {}),
            ("device", "device.appearance", {"style": 2}),
            (
                "device",
                "device.appearance",
                {"style": "dark", "orientation": "portrait"},
            ),
            ("device", "device.rotate", {"orientation": "portrait", "wait": 1}),
            ("device", "device.rotate", {}),
            ("device", "device.trust", {"certificate": "/etc/ca.pem"}),
            ("device", "state.status", {}),
            ("state", "device.rotate", {"orientation": "portrait"}),
            ("up", "device.rotate", {"orientation": "portrait"}),
        ):
            with (
                self.subTest(serves=serves, method=method, spec=spec),
                self.assertRaises(F.Fail),
            ):
                ask(serves, method, spec, cmd_appearance=lambda a: self.fail("ran"))

    def test_the_public_cli_hands_them_to_the_core(self) -> None:
        from frostline_commands import input as device_input
        from frostline_commands import specs

        self.assertEqual(getattr(specs.ROTATE.handler, "name", None), "core_only")
        with self.assertRaises(F.Fail) as refused:
            device_input.core_only(argparse.Namespace(), host())
        self.assertIn(
            "device rotate run through the Go core", refused.exception.message
        )
        self.assertEqual(F.parser().parse_args(["_runtime", "device"]).serves, "device")


if __name__ == "__main__":
    unittest.main()
