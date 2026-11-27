"""frostline_served: the relay that moves a restricted member's call into the service user's own systemd manager."""

import ast
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_served as SERVED  # noqa: E402

# The relay in a process of its own, with systemd's two clients and the cgroup root replaced by the test's.
DRIVE = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import frostline_served as served
root = Path(sys.argv[2])
served.SYSTEMD_RUN, served.SYSTEMCTL = str(root / "systemd-run"), str(root / "systemctl")
served.CGROUP_ROOT = root / "cgroup"
sys.exit(served.main(sys.argv[3:]))
"""

# systemd-run: records its words, then runs the program after "--" and returns its status, as --wait --pipe does.
SYSTEMD_RUN = """#!/bin/sh
printf '%s\\n' "$@" > "{root}/run.words"
while [ "$1" != -- ]; do shift; done
shift
exec 3<&0
"$@" <&3 &
echo $! > "{root}/main.pid"
wait $!
"""

# systemctl: records each call; "kill" reaches the main process, as --kill-whom=main does.
SYSTEMCTL = """#!/bin/sh
shift
printf '%s\\n' "$*" >> "{root}/systemctl.log"
if [ "$1" = kill ]; then
  [ -s "{root}/main.pid" ] || exit 1
  kill -"${{3#--signal=}}" "$(cat "{root}/main.pid")"
fi
"""


class CommandTests(unittest.TestCase):
    def test_words_are_literal_and_no_value_is_on_the_line(self) -> None:
        line = SERVED.command(
            "u.service",
            "frostline-served-1003.slice",
            "/",
            ["SUDO_USER", "bad name"],
            ["/kit/bin/frostline", "type", "$HOME", "%h"],
        )
        self.assertIn("--expand-environment=no", line)
        self.assertIn("--description=frostline served call", line)
        self.assertIn("KillMode=process", line)
        self.assertIn("UMask=0022", line)
        self.assertIn(
            "--setenv=SUDO_USER", line
        )  # by name: systemd-run reads the value from its environment
        self.assertFalse(
            [
                w
                for w in line
                if w.startswith("--setenv=") and ("=" in w[9:] or " " in w)
            ]
        )
        self.assertEqual(
            line[line.index("--") + 1 :], ["/kit/bin/frostline", "type", "$HOME", "%h"]
        )

    def test_the_slice_is_the_members_uid_from_sudo(self) -> None:
        self.assertEqual(SERVED.slice_name("1003"), "frostline-served-1003.slice")
        for bad in ("", "alice", "10-03", "-1"):
            with self.assertRaises(ValueError):
                SERVED.slice_name(bad)

    def test_a_limit_is_named_only_when_its_counter_moved(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            self.assertEqual(
                SERVED.counters(directory), {"MemoryMax": 0, "TasksMax": 0}
            )
            (directory / "memory.events").write_text(
                "low 0\nmax 9\noom 1\noom_kill 2\n"
            )
            (directory / "pids.events").write_text("max 3\n")
            after = SERVED.counters(directory)
        self.assertEqual(after, {"MemoryMax": 2, "TasksMax": 3})
        self.assertIsNone(SERVED.limit_message(after, after))
        message = SERVED.limit_message({"MemoryMax": 2, "TasksMax": 0}, after)
        assert message is not None
        self.assertIn("1024 processes and threads", message)
        self.assertNotIn("memory", message)


class RelayTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name, text in (("systemd-run", SYSTEMD_RUN), ("systemctl", SYSTEMCTL)):
            path = self.root / name
            path.write_text(text.format(root=self.root))
            path.chmod(0o700)
        with mock.patch.object(SERVED, "CGROUP_ROOT", self.root / "cgroup"):
            self.slice_dir = SERVED._slice_dir("frostline-served-1003.slice")
        self.slice_dir.mkdir(parents=True)
        (self.slice_dir / "pids.max").write_text("1024\n")
        (self.slice_dir / "memory.max").write_text("4294967296\n")

    def relay(self, script: str, **extra: str) -> "subprocess.Popen[str]":
        env = {
            "PATH": "/usr/bin:/bin",
            "SUDO_UID": "1003",
            "FROSTLINE_OUTPUT": "json",
            **extra,
        }
        return subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-c",
                DRIVE,
                str(TOOLS),
                str(self.root),
                "/bin/sh",
                "-c",
                script,
            ],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def test_streams_status_environment_and_origin_pass_through(self) -> None:
        relay = self.relay(
            'read line; echo "$line $SECRET ${FROSTLINE_ORIGIN_CGROUP:+origin}"; exit 7',
            SECRET="s3",
        )
        out, err = relay.communicate("in\n", timeout=30)
        self.assertEqual((relay.returncode, out), (7, "in s3 origin\n"), err)
        words = (self.root / "run.words").read_text().splitlines()
        self.assertIn("--setenv=SECRET", words)
        self.assertIn("--slice=frostline-served-1003.slice", words)
        self.assertNotIn("s3", " ".join(words))
        log = (self.root / "systemctl.log").read_text()
        self.assertNotIn("set-property", log)  # the slice already had its limits
        self.assertIn("reset-failed frostline-served-", log)

    def test_a_slice_without_every_limit_gets_them_first(self) -> None:
        (self.slice_dir / "memory.max").write_text(
            "max\n"
        )  # the task limit alone is not enough
        relay = self.relay("exit 0")
        relay.communicate(timeout=30)
        self.assertEqual(relay.returncode, 0)
        self.assertEqual(
            (self.root / "systemctl.log").read_text(),
            "set-property --runtime frostline-served-1003.slice MemoryMax=4294967296 TasksMax=1024\n",
        )

    def test_term_reaches_the_main_process(self) -> None:
        relay = self.relay(
            "trap 'echo got-term; exit 43' TERM; echo ready; sleep 30 >/dev/null 2>&1 & wait $!"
        )
        assert relay.stdout is not None
        self.assertEqual(relay.stdout.readline(), "ready\n")
        relay.terminate()
        out, err = relay.communicate(timeout=30)
        self.assertEqual((relay.returncode, out.splitlines()[0]), (43, "got-term"), err)

    def test_a_call_that_fails_on_a_limit_says_which(self) -> None:
        relay = self.relay(
            f"printf 'max 1\\n' > '{self.slice_dir}/pids.events'; exit 1"
        )
        out, err = relay.communicate(timeout=30)
        self.assertEqual(relay.returncode, 1)
        record = json.loads(out.strip().splitlines()[-1])
        self.assertEqual((record["ok"], record["error"]), (False, "full"))
        self.assertIn("1024 processes and threads", record["message"])
        self.assertIn("1024 processes and threads", err)

    def test_without_a_member_uid_nothing_starts(self) -> None:
        relay = self.relay("echo ran", SUDO_UID="")
        out, _ = relay.communicate(timeout=30)
        self.assertEqual(relay.returncode, 3)
        self.assertNotIn("ran\n", out)
        self.assertFalse((self.root / "run.words").exists())


class LauncherTests(unittest.TestCase):
    """The kit's bin/frostline, as make_kit412 writes it, run by sh with a stand-in relay and a stand-in status file."""

    def launch(self, filtered: int, sudo_user: str | None) -> str:
        tree = ast.parse((TOOLS.parent / "kit" / "make_kit412.py").read_text())
        [text] = [
            ast.literal_eval(next(k.value for k in node.keywords if k.arg == "text"))
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and getattr(node.func, "id", "") == "put"
            and getattr(node.args[0], "value", "") == "bin/frostline"
        ]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "status").write_text(
                f"Name:\tsh\nSeccomp:\t{filtered}\nSeccomp_filters:\t1\n"
            )
            (root / "kit/bin").mkdir(parents=True)
            (root / "kit/stack/tools").mkdir(parents=True)
            launcher = root / "kit/bin/frostline"
            launcher.write_text(text.replace("/proc/self/status", str(root / "status")))
            (root / "kit/stack/tools/frostline_served.py").write_text(
                "import sys\nprint('moved', sys.argv[2:], sys.stdin.read())\n"
            )
            # the direct route's CLI, so that a call that stays says so
            (root / "kit/stack/tools/frostline.py").write_text(
                "import sys\ndef main():\n    print('stayed', sys.argv[1:], sys.stdin.read())\n"
            )
            env = {
                "PATH": "/usr/bin:/bin",
                "FROSTLINE_STATE": str(root),
                "FROSTLINE_NO_PYCACHE": "1",
            }
            if sudo_user is not None:
                env["SUDO_USER"] = sudo_user
            (root / "kit/stack/tools/frostline_pyc.py").write_text(
                "def use(path):\n    pass\n"
            )
            done = subprocess.run(
                ["/bin/sh", str(launcher), "run-session", "a b"],
                input="framed",
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def test_a_filtered_sudo_call_moves_with_its_own_stdin(self) -> None:
        self.assertEqual(self.launch(2, "alice"), "moved ['run-session', 'a b'] framed")

    def test_other_calls_stay(self) -> None:
        stayed = "stayed ['run-session', 'a b'] framed"
        self.assertEqual(self.launch(0, "alice"), stayed)  # an ssh session
        self.assertEqual(self.launch(2, None), stayed)  # not a member's sudo


if __name__ == "__main__":
    unittest.main()
