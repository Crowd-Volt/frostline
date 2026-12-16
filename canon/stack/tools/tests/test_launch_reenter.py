"""A caller outside a user session (a CI runner's job is a system service) reaches the namespace service by running the launcher
again as a unit of its own user manager. MEASURED on a hosted GitHub arm64 runner with 4.38.10: `frostline setup` ended
"your processes are in /system.slice/hosted-compute-agent.service, not a user session" and the install failed."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_launch as L  # noqa: E402

ENTER = ["enter", "--", "/usr/bin/python3", "-B", "kit-tool.py"]


class Reenter(unittest.TestCase):
    def test_the_unit_gets_the_environment_by_name_only(self) -> None:
        argv = L.user_unit_argv(
            ENTER,
            "u.service",
            0o027,
            ["TOKEN", "LD_PRELOAD", "PYTHONPATH", "SUDO_UID", "BASH_FUNC_x%%"],
        )
        self.assertEqual(argv[:2], ["/usr/bin/systemd-run", "--user"])
        for flag in (
            "--pipe",
            "--wait",
            "--same-dir",
            "--property=UMask=0027",
            "--property=KillMode=process",  # a detached worker the call starts outlives the call (12-16)
            "--unit=u.service",
        ):
            self.assertIn(flag, argv)
        self.assertEqual(
            [a for a in argv if a.startswith("--setenv")], ["--setenv=TOKEN"]
        )
        self.assertEqual(
            argv[argv.index("--") + 1 :], [os.path.realpath(L.__file__), *ENTER]
        )

    def test_the_own_cgroup_is_the_unified_row(self) -> None:
        with tempfile.NamedTemporaryFile("w") as f:
            f.write("1:name=x:/y\n0::/system.slice/runner.service\n")
            f.flush()
            self.assertEqual(L.own_cgroup(f.name), "/system.slice/runner.service")

    def enter(self, cgroup: str, env: dict[str, str]) -> tuple[int, list[str], str]:
        called: list[str] = []
        err = io.StringIO()
        with (
            mock.patch.object(L, "own_cgroup", lambda: cgroup),
            mock.patch.object(
                L,
                "run_through_service",
                lambda kind, argv, **kw: called.append("service") or 0,
            ),
            mock.patch.object(L.subprocess, "Popen") as popen,
            mock.patch.object(L.os.path, "exists", lambda p: True),
            mock.patch.object(L.signal, "signal"),
            mock.patch.dict(os.environ, env),
            contextlib.redirect_stderr(err),
        ):
            popen.return_value.wait.return_value = 7
            code = L.main(["enter", *ENTER[1:]])
            if popen.called:
                called.append("user unit")
        return code, called, err.getvalue()

    def test_a_system_service_caller_runs_again_in_its_user_manager(self) -> None:
        self.assertEqual(
            self.enter("/system.slice/runner.service", {})[:2], (7, ["user unit"])
        )

    def test_a_user_session_caller_asks_the_service_at_once(self) -> None:
        self.assertEqual(
            self.enter("/user.slice/user-1000.slice/session-1.scope", {})[:2],
            (0, ["service"]),
        )

    def test_it_never_runs_itself_again_twice(self) -> None:
        code, called, err = self.enter(
            "/system.slice/runner.service", {L.REENTERED: "1"}
        )
        self.assertEqual((code, called), (2, []))
        self.assertIn("enable-linger", err)


if __name__ == "__main__":
    unittest.main()
