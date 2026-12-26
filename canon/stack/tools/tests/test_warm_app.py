"""`_warm-app`: what `add` leaves to the launch machinery once the Go core filed an app (lifecycle.warm_app)."""

import argparse
import fcntl
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
from frostline_commands import lifecycle, up_effects  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + bytes(16)
RAW = bytes(range(8))  # the warm-up's display pixels


def _host(
    root: Path, runs: list, *, live: bool = False, needs: str | None = None
) -> mock.MagicMock:
    host = mock.MagicMock()
    host.INSTALLED, host.MULTI, host.CALLER, host.DEVICE = True, True, "alice", None
    host.entry_file = str(root / "frostline_core.py")
    host.KIT_FRONT = "/opt/frostline/bin/frostline"
    host.time.time.side_effect = iter(range(100, 200))
    host.read_session.return_value = {"state": "ready"} if live else None
    host.supervisor_alive.return_value = live
    warm = {
        "id": "sid1",
        "device": "d3",
    }  # the warm-up's session, live once it launched
    host.live_sessions.side_effect = lambda: [("d3", warm)] if runs else []
    host.frame_bytes.side_effect = lambda s: RAW if s is warm else None
    host.scene_orientation.return_value = 3
    host.interface_frame.side_effect = lambda raw, o: (raw[::-1], 2, 1)
    host.png_bytes.side_effect = lambda rgba, w, h: (
        PNG if (rgba, w, h) == (RAW[::-1], 2, 1) else b""
    )
    host._app_needs_services.return_value = needs
    host._ls_any_kept.return_value = False
    host._ls_kept.return_value = None
    host._bg_ls_queue.return_value = {"state": "queued"}
    host._order_over_budget.return_value = None
    host._order_provisional.return_value = {
        "ok": True,
        "seconds": 0.5,
        "order": {"bytes": 1},
        "provisional": "later",
    }
    host._prewarm_order.side_effect = AssertionError(
        "add records no order itself (#3334)"
    )
    host.warm_shots_dir.return_value = root / "shots"
    host.own_launch_session.return_value = "sid1"
    host.down_own.side_effect = lambda me, sid, why: [
        *me,
        "down",
        "--session",
        sid,
    ]  # the CLI list it was given, then the stop

    def run(argv: list[str], **kw: str | bool | dict[str, str]) -> SimpleNamespace:
        runs.append((argv, cast("dict[str, Any]", kw)))
        out = (
            json.dumps(
                {
                    "ok": True,
                    "boot": {"first_frame": 5.5},
                    "run": "/r",
                    "session": "sid1",
                    "device": host.DEVICE or "d3",
                }
            )
            if "_runtime" in argv
            else ""
        )
        return SimpleNamespace(stdout=out, stderr="", returncode=0)

    host.subprocess.run.side_effect = run
    return host


class WarmApp(unittest.TestCase):
    def test_a_warm_up_gone_before_its_frame_has_no_screenshot(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            host = _host(Path(d), [])
            host.live_sessions.side_effect = None
            host.live_sessions.return_value = [("d3", {"id": "someone-else"})]
            got = lifecycle.warm_app(
                argparse.Namespace(
                    app="/s/apps/alice/X.app",
                    name="alice/X",
                    bundle_id="b.x",
                    no_warm=False,
                ),
                host,
            )
        warm = cast("dict[str, Any]", got["warm"])
        self.assertTrue(warm["ok"])
        self.assertIsNone(warm["screenshot"])  # never another session's screen
        host.frame_bytes.assert_not_called()

    def test_a_failed_warm_up_says_whether_it_was_the_app(self) -> None:
        """The core tells "this app does not start" from "no device was free" by the launch's own error code (add.go doesNotStart)."""
        for error, message in (
            ("launch-failed", "app exited before first UI: dyld: Library not loaded"),
            ("busy", "every device is in use"),
        ):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as d:
                host = _host(Path(d), [])
                host.down_own.side_effect = None
                host.down_own.return_value = None
                host.subprocess.run.side_effect = None
                host.subprocess.run.return_value = SimpleNamespace(
                    stdout=json.dumps(
                        {"ok": False, "error": error, "message": message, "run": "/r"}
                    ),
                    stderr="",
                    returncode=1,
                )
                got = lifecycle.warm_app(
                    argparse.Namespace(
                        app="/s/apps/alice/X.app",
                        name="alice/X",
                        bundle_id="b.x",
                        no_warm=False,
                    ),
                    host,
                )
            warm = cast("dict[str, Any]", got["warm"])
            self.assertEqual(
                (warm["ok"], warm["error"], warm["message"], warm["run"]),
                (False, error, message, "/r"),
            )

    def test_no_warm_asks_only_for_the_services_prep(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            runs: list[tuple[list[str], dict[str, Any]]] = []
            host = _host(Path(d), runs, needs="learned")
            got = lifecycle.warm_app(
                argparse.Namespace(
                    app="/s/apps/alice/X.app",
                    name="alice/X",
                    bundle_id="b.x",
                    no_warm=True,
                ),
                host,
            )
        self.assertEqual(got, {"ls_prep": {"state": "queued", "why": "learned"}})
        self.assertEqual(runs, [])

    def test_the_word_for_a_localhost_of_its_own_is_noted_before_anything_starts(
        self,
    ) -> None:
        """Its own launch and the LaunchServices prep, queued here, read the note (test_up_own_localhost)."""
        walled = {"state": "ready", "variant": "lean+ownlocalhost"}
        for own, device, want in (
            (False, None, []),
            (True, None, ["key"]),
            (False, walled, ["key"]),  # relaunch --app DIR: the device goes on
            (False, {"state": "ready", "variant": "lean"}, []),
            (False, {"state": "ended", "variant": "ownlocalhost"}, []),
        ):
            with (
                self.subTest(own=own, device=device),
                tempfile.TemporaryDirectory() as d,
            ):
                host = _host(Path(d), [], needs="learned")
                host.CFG.protected = Path(d)
                host.readahead_key.return_value = "key"
                host.read_session.return_value = device
                host.supervisor_alive.return_value = (
                    device is not None and device["state"] == "ready"
                )
                noted: list[str] = []
                host._bg_ls_queue.side_effect = lambda *_a, d=d, noted=noted: (
                    noted.extend(p.name for p in Path(d).glob("own-localhost/*"))
                    or {"state": "queued"}
                )
                lifecycle.warm_app(
                    argparse.Namespace(
                        app="/s/apps/alice/X.app",
                        name="alice/X",
                        bundle_id="b.x",
                        no_warm=True,
                        own_localhost=own,
                    ),
                    host,
                )
                host._bg_ls_queue.assert_called_once()
                self.assertEqual(noted, want)

    def test_warm_launches_the_registry_app_as_its_caller_then_ends_its_own_session(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as d,
            mock.patch.dict(
                os.environ,
                {"FROSTLINE_CORE_NONDUMPABLE": "1", "FROSTLINE_GATED": "alice"},
            ),
        ):
            runs: list[tuple[list[str], dict[str, Any]]] = []
            host = _host(Path(d), runs)
            got = lifecycle.warm_app(
                argparse.Namespace(
                    app="/s/apps/alice/X.app",
                    name="alice/X",
                    bundle_id="b.x",
                    no_warm=False,
                ),
                host,
            )
            warm = cast("dict[str, Any]", got["warm"])
            self.assertEqual(Path(warm["screenshot"]).read_bytes(), PNG)  # it wrote it
        self.assertTrue(warm["ok"])
        self.assertEqual(warm["first_frame_s"], 5.5)
        # this clock moves a second at each look: until the launch had answered, then with the picture taken and the phone stopped
        self.assertEqual((warm["waited_s"], warm["seconds"]), (1, 3))
        self.assertEqual(Path(warm["screenshot"]).name, "alice-X-first.png")
        argvs = [argv for argv, _ in runs]
        self.assertEqual(
            argvs[0][3:], ["--device", "auto", "_runtime", "up"]
        )  # the runtime's own launch: `boot.run` of `up`, on a free device slot (#3334)
        request = json.loads(runs[0][1]["input"])
        self.assertEqual(request["method"], "boot.run")
        self.assertEqual(request["spec"]["words"][:2], ["--app", "/s/apps/alice/X.app"])
        # #3342: no `look` (it cannot reach the warm-up): the frame was read from its session and turned upright
        host.interface_frame.assert_called_once_with(RAW, 3)
        self.assertEqual(argvs[1][3:], ["--device", "d3", "down", "--session", "sid1"])
        self.assertEqual(
            len(argvs), 2
        )  # no order launch (#3334): the background pass records it
        host._order_provisional.assert_called_once()
        self.assertEqual(
            host._order_provisional.call_args.args[2], lifecycle.ORDER_LATER
        )
        host._cache_reorder_kick.assert_called_once()  # after the queue: the warm-up's own down kicked before it
        self.assertEqual(warm["order"]["provisional"], "later")
        for _, kw in runs:
            self.assertNotIn(
                "FROSTLINE_CORE_NONDUMPABLE", kw["env"]
            )  # a launch of its own, not a core call
            self.assertEqual(kw["env"]["FROSTLINE_OUTPUT"], "json")
            self.assertEqual(kw["env"]["FROSTLINE_GATED"], "alice")
        self.assertEqual(runs[0][1]["env"]["FROSTLINE_READAHEAD_TRACE"], "1")

    def test_a_live_session_skips_the_warm_up_and_a_cold_services_host_warms_without_them(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            runs: list[tuple[list[str], dict[str, Any]]] = []
            host = _host(Path(d), runs, live=True)
            got = lifecycle.warm_app(
                argparse.Namespace(
                    app="/a.app", name="a", bundle_id=None, no_warm=False
                ),
                host,
            )
            self.assertEqual(
                got["warm"],
                {"skipped": "another app is running; it warms up on its first launch"},
            )
            self.assertEqual(runs, [])
            host = _host(Path(d), runs, needs="learned")
            got = lifecycle.warm_app(
                argparse.Namespace(
                    app="/a.app", name="a", bundle_id="b", no_warm=False
                ),
                host,
            )
        self.assertIn(
            "noautoservices", json.loads(runs[0][1]["input"])["spec"]["words"]
        )
        warm = cast("dict[str, Any]", got["warm"])
        self.assertIn("services", warm)
        self.assertNotIn("order", warm)
        host._prewarm_order.assert_not_called()

    def test_a_members_app_the_core_just_filed_needs_no_read_check_of_hers(
        self,
    ) -> None:
        """lab 5 r19: the member's `add` answered warm ok false; the prep refused the path she cannot read (it is the registry's)"""
        with tempfile.TemporaryDirectory() as d:
            runs: list[tuple[list[str], dict[str, Any]]] = []
            host = _host(Path(d), runs, needs="learned")
            host.USERS.is_admin.return_value = False
            host.USERS.member_may_read.side_effect = AssertionError("read as a file")
            got = lifecycle.warm_app(
                argparse.Namespace(
                    app="/s/apps/alice/X.app",
                    name="alice/X",
                    bundle_id="b.x",
                    no_warm=True,
                ),
                host,
            )
        self.assertEqual(got, {"ls_prep": {"state": "queued", "why": "learned"}})


class FirstAddSharesTheBox(unittest.TestCase):
    """#3334: the first `add` of a build warmed it up in the solo session, which holds the host LAUNCH.lock exclusive, so every
    device `up` on the box was refused busy until the add ended (MEASURED lab 13, 4.38.45: 3 of 3 runs). A device takes the
    lock shared (up_effects.share_the_box); the warm-up now names a device too, so another device starts beside it."""

    def test_another_devices_up_starts_while_an_add_warms_up(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            lock = Path(d) / "LAUNCH.lock"
            outcome: dict[str, object] = {}
            runs: list[tuple[list[str], dict[str, Any]]] = []
            host = _host(Path(d), runs)
            plain = host.subprocess.run.side_effect

            def launch(
                argv: list[str], **kw: str | bool | dict[str, str]
            ) -> SimpleNamespace:
                if "_runtime" not in argv:
                    return plain(argv, **kw)
                head = argv[: argv.index("_runtime")]
                device = (
                    head[head.index("--device") + 1] if "--device" in head else None
                )
                warm_fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
                # the launch's hold: a device's is shared, the solo session's exclusive (frostline_core L4-0097)
                fcntl.flock(
                    warm_fd,
                    (fcntl.LOCK_SH if device else fcntl.LOCK_EX) | fcntl.LOCK_NB,
                )
                try:
                    outcome["device"] = device
                    other = mock.MagicMock()
                    other._launch_lock.side_effect = lambda fd, mode, timeout=30: (
                        fcntl.flock(fd, mode | fcntl.LOCK_NB)
                    )
                    other.live_sessions.return_value = [("p", {"device": device})]
                    other._session_device.return_value = (
                        None if device is None else "d3"
                    )
                    other.busy_solo_holds_box.side_effect = RuntimeError(
                        "busy: a solo session is using the whole box"
                    )
                    up_fd = os.open(lock, os.O_RDWR)
                    try:
                        up_effects.share_the_box(
                            other, up_fd
                        )  # another device's `up`, as it starts
                        outcome["other_up"] = "started"
                    except RuntimeError as e:
                        outcome["other_up"] = str(e)
                    finally:
                        os.close(up_fd)
                finally:
                    os.close(warm_fd)
                return plain(argv, **kw)

            host.subprocess.run.side_effect = launch
            host._prewarm_order.side_effect = (
                None  # this test is about the warm launch's hold only
            )
            got = lifecycle.warm_app(
                argparse.Namespace(
                    app="/s/apps/X.app", name="X", bundle_id=None, no_warm=False
                ),
                host,
            )
        self.assertTrue(cast("dict[str, Any]", got["warm"])["ok"])
        self.assertEqual(outcome["other_up"], "started")
        self.assertEqual(outcome["device"], "auto")

    def test_an_add_naming_a_device_warms_on_it_and_a_busy_box_skips_the_trace(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            runs: list[tuple[list[str], dict[str, Any]]] = []
            host = _host(Path(d), runs)
            host.DEVICE = "alice-1"
            host.live_sessions.side_effect = None
            host.live_sessions.return_value = [
                ("p", {"device": "d2"}),
                ("q", {"device": host.BG_DEVICE}),
            ]
            lifecycle.warm_app(
                argparse.Namespace(
                    app="/a.app", name="a", bundle_id=None, no_warm=False
                ),
                host,
            )
        self.assertEqual(runs[0][0][3:5], ["--device", "alice-1"])
        self.assertNotIn(
            "FROSTLINE_READAHEAD_TRACE", runs[0][1]["env"]
        )  # d2 is another device's launch
        host._order_provisional.assert_called_once()  # queued for the background pass, never recorded with d2 up

    def test_a_plain_up_takes_a_free_device_instead_of_waiting_for_an_add_warm_up(
        self,
    ) -> None:
        """a plain `up` (the solo session) waited for the warm-up's device to end (MEASURED lab 13: 15.9 s against ~10 s);
        beside only tool devices it takes a free device (L4-0232 c), and an add's warm-up is one of them"""

        class Reserved(Exception):
            pass

        def reserve(live_id: str) -> argparse.Namespace:
            host = mock.MagicMock()
            host.DEVICE, host.SOLO, host.GATED, host.AGENT_ROOT = (
                None,
                False,
                False,
                Path("/s/agent"),
            )
            host.live_sessions.return_value = [
                ("/s/agent/devices/d1/session.json", {"id": live_id, "state": "ready"})
            ]
            host.readahead_start.side_effect = (
                Reserved  # past the device decision: the test ends here
            )
            a = argparse.Namespace(no_wait=False, standby=False, _pool=None, _locks=[])
            intent = up_effects.LaunchIntent(
                None, None, None, float("inf"), 0, None, {}, {}
            )
            with mock.patch.dict(os.environ), self.assertRaises(Reserved):
                up_effects.reserve_launch(a, host, intent)
            a.host = host
            return a

        moved = reserve("add-warm-1797518532-4242")
        moved.host.select_auto_device.assert_called_once()
        self.assertIn("add's warm-up", moved._moved)
        stays = reserve(
            "agent-20261217T144213-815729482"
        )  # somebody's own device: the plain up is solo, as before
        stays.host.select_auto_device.assert_not_called()

    def test_the_warm_up_session_is_named_as_an_add_warm_up(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            runs: list[tuple[list[str], dict[str, Any]]] = []
            host = _host(Path(d), runs)
            lifecycle.warm_app(
                argparse.Namespace(
                    app="/a.app", name="a", bundle_id=None, no_warm=False
                ),
                host,
            )
        words = json.loads(runs[0][1]["input"])["spec"]["words"]
        self.assertTrue(
            words[words.index("--name") + 1].startswith(up_effects.ADD_WARM_UP)
        )


if __name__ == "__main__":
    unittest.main()
