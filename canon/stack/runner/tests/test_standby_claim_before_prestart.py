"""perf-blitz-01 fix b: a warm-pool claim already in CONTROL when the standby's runner reaches its pre-start makes generation 1 a
plain start of the claimed app (no empty generation, no bind), taken by standby_wait's own checks and rename. A claim that lands
after that look (the race window: between the early take and the pre-start's device_generation call) or after the pre-start
binds the pre-started generation, as before. The claim is taken once in every case.

perf-blitz-01 fix a: a claim already waiting when the pre-started generation answers R (it landed while that generation started)
binds at once: no post-R quiet window (standby_settle) and no standby.ready. A claim that lands during the quiet window or after
standby.ready binds after both, as before."""

import importlib.util
import json
import socket
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location(
    "provider_runner_claim_early", ROOT / "runtime/app-runner/run.py"
)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
APP_LINES = ["argv\t2\t/claimed.app/Claim"]
Hook = Callable[[], None] | None


class Started(Exception):
    """the runner asked the device host for a generation that runs the app (fresh or bound): the test's end"""


class Generation:
    """the launcher's side of the bind channel (launcher.c standby_bind): ready, then one bind or the close"""

    pid, returncode = 4242, None

    def __init__(self, chan: socket.socket) -> None:
        self.chan = chan
        chan.send(b"R 4242\n")

    def poll(self) -> None:
        return None

    def wait(
        self, timeout: float | None = None
    ) -> int:  # the runner's end closes the bind and waits for it
        return 0


class ClaimBeforePrestart(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        self.control = root / "control"
        for folder in (self.control, root / "users", root / "seed", root / "frames"):
            folder.mkdir()
        (root / "stdout.log").touch()
        (root / "stderr.log").touch()
        self.ours, self.theirs = socket.socketpair(
            socket.AF_UNIX, socket.SOCK_SEQPACKET
        )
        self.addCleanup(self.ours.close)
        self.addCleanup(self.theirs.close)
        self.device = SimpleNamespace(
            bind=self.ours, pid=123, channel=Mock(), poll=lambda: None
        )
        self.generations: list[tuple[int, list[str]]] = []
        self.binds: list[list[str]] = []
        self.verified: list[dict] = []
        self.settles = 0
        self.claimed = {"bundle_id": "claim", "executable": "Claim"}
        self.lsd_kept: list[Path] = []
        self.lsd_keep = Mock(return_value=True)
        self.registered: set[str] | None = None  # the apps that need no registration

    def claim(self) -> None:
        tmp = self.control / ".frostline-claim.req.tmp"
        tmp.write_text(json.dumps({"t": time.time(), "app": "/claimed.app"}))
        tmp.rename(self.control / runner.STANDBY_CLAIM)

    def state(self) -> dict:
        server = Mock()
        server.__enter__ = lambda _self: server
        server.proc.pid = 2

        def make_server(*_: object) -> Mock:
            return server

        make_server.__enter__ = SimpleNamespace(guest_guarded=True)
        root = self.root
        return dict(
            args=SimpleNamespace(
                standby_claim=True,
            runtime_base_layer=None,
                relaunch_requests=True,
                relaunch_keep_server=True,
                device_host=True,
                seconds=100,
                textinputui_input=None,
                lsd_register_app=False,
                guest_root=False,
            ),
            generation=1,
            start=runner.time.monotonic(),
            prefix=root,
            run=root,
            control=self.control,
            app=root,
            app_copy=root,
            receipt={"executable": "Profile", "bundle_id": "profile"},
            users=root / "users",
            standby_seed=root / "seed",
            argv=["Profile"],
            env={},
            integrity={"revoked": None},
            bootstrap=None,
            record={
                "launch": {"argv": ["Profile"]},
                "launch_orientation": {"orientation": 1},
            },
            save=Mock(),
            seeded={},
            h=SimpleNamespace(Server=make_server, SERVER="darlingserver"),
            build={"artifacts": {"darlingserver": {"path": "/fake/darlingserver"}}},
        )

    def run_runner(self, on_prestart: Hook = None, on_settled: Hook = None) -> dict:
        """_generations up to the first generation that runs the app; returns the run record"""
        state = self.state()

        def device_generation(
            prefix: Path, host: object, gen: int, lines: list[str]
        ) -> Generation:
            self.generations.append((gen, list(lines)))
            if "standby\t1" in lines:  # the pre-start: an empty generation
                if on_prestart:
                    on_prestart()
                return Generation(self.theirs)
            raise Started

        def bind_send(
            chan: socket.socket, lines: list[str], timeout: float = 10.0
        ) -> tuple[int, int]:
            self.binds.append(list(lines))
            raise Started

        def settle(*_a: object, **_k: object) -> tuple[int, float]:
            self.settles += 1
            if on_settled:
                on_settled()
            return 0, 0

        def requests(*asked: object) -> list[str]:
            self.registered = set(cast("set[str]", asked[-1]))
            return list(APP_LINES)

        def verify(body: dict, record: dict) -> tuple[str, dict]:
            self.verified.append(body)
            return "/claimed.app", dict(self.claimed)

        with patch.multiple(
            runner,
            device_host_start=Mock(return_value=self.device),
            standby_generation_supported=Mock(return_value=True),
            ptracer_for=Mock(return_value="2:42"),
            ptrace_policy=Mock(return_value=1),
            descendants=Mock(return_value=[]),
            standby_settle=settle,
            device_generation=device_generation,
            standby_bind_send=bind_send,
            _load_watch_module=Mock(return_value=None),
            launch_orientation=Mock(return_value={"orientation": 1}),
            pid_identity=Mock(
                return_value=SimpleNamespace(why_refused=lambda *_: None)
            ),
            relaunch_app_verify=verify,
            device_requests=requests,
            device_reg_key=Mock(return_value="claimed"),
            standby_lsd_kept=Mock(return_value=self.lsd_kept),
            standby_lsd_keep=self.lsd_keep,
            device_host_stop=Mock(),
            record_unit_cgroup=Mock(),
        ):
            with self.assertRaises(Started):
                runner._generations(state)
            runner._runner_end(state)
        self.assertEqual(len(self.verified), 1, "the claim is taken and verified once")
        self.assertFalse((self.control / runner.STANDBY_CLAIM).exists())
        self.assertTrue((self.control / "frostline-claim.taken").exists())
        return state["record"]["launch"]["standby"]

    def test_a_claim_before_the_prestart_starts_generation_1_with_the_app(self) -> None:
        self.claim()
        sb = self.run_runner()
        self.assertEqual(
            self.generations, [(1, APP_LINES)]
        )  # one generation, the app's: no empty one
        self.assertEqual(self.binds, [])  # and no bind step
        self.assertTrue(sb["claimed_before_prestart"])
        self.assertNotIn("generation", sb)
        self.assertEqual(sb["ended"], "claimed")
        self.assertIsNone(self.device.bind)  # no generation was handed the bind channel
        self.assertFalse((self.control / runner.STANDBY_READY).exists())

    def test_race_a_claim_between_the_early_look_and_the_prestart_binds_at_ready(self) -> None:
        # the window: the early take found nothing, then the claim lands as the pre-start's device_generation is sent, before
        # the generation's R. fix a: it binds at R, with no quiet window and no standby.ready.
        sb = self.run_runner(on_prestart=self.claim)
        self.assert_bind_path(sb, at_ready=True)

    def test_a_claim_after_the_prestart_binds_as_before(self) -> None:
        sb = self.run_runner(on_settled=self.claim)
        self.assert_bind_path(sb)

    def test_a_claim_after_standby_ready_binds_as_before(self) -> None:
        def claim_once_ready() -> None:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if (self.control / runner.STANDBY_READY).exists():
                    self.claim()
                    return
                time.sleep(0.02)

        waiter = threading.Thread(target=claim_once_ready)
        waiter.start()
        self.addCleanup(waiter.join)
        sb = self.run_runner()
        self.assert_bind_path(sb)

    def assert_bind_path(self, sb: dict, at_ready: bool = False) -> None:
        self.assertEqual(len(self.generations), 1)
        gen, lines = self.generations[0]
        self.assertEqual(
            (gen, lines[0]), (1, "standby\t1")
        )  # the pre-started empty generation
        self.assertEqual(self.binds, [APP_LINES])  # the claimed app went in by the bind
        self.assertEqual(sb["generation"]["state"], "waiting")
        self.assertNotIn("claimed_before_prestart", sb)
        self.assertEqual(sb["ended"], "claimed")
        # fix a: a claim waiting at R skips the quiet window and the ready file; any later claim comes after both
        self.assertEqual(sb["generation"].get("claim_at_ready", False), at_ready)
        self.assertEqual(self.settles, 0 if at_ready else 1)
        self.assertEqual(
            (self.control / runner.STANDBY_READY).exists(), not at_ready
        )


if __name__ == "__main__":
    unittest.main()
