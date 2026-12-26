"""Step workers stay dumpable only when they hold nothing of their step's (root ruling 12-07 on #2134 B'; frostline_guard).

Each detached worker a core step starts (the recorder, a cache build, an order check) is started from a step's environment (core
marker, secrets, an inheritable fd, the step's own files) by its real spawn code; a probe in its place reports, at its exec, whether
the CLI's first check let it run and what it holds. Under hidepid=invisible a non-dumpable worker is hidden from its own account."""

import contextlib
import ctypes
import json
import os
import socket
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

import frostline_guard as G
from test_wait import F

TOOLS = Path(G.__file__).resolve().parent
PROBE = """import ctypes, json, os, sys
sys.path.insert(0, sys.argv[1])
import frostline_guard as G
try:
    G.enter_process()
    refused = None
except SystemExit as e:
    refused = str(e)
fds = sorted(G._fd_ids())
status = dict(l.rstrip('\\n').split(':\\t', 1) for l in open('/proc/self/status') if ':\\t' in l)
with open(sys.argv[2], 'w') as fh:
    json.dump({'refused': refused, 'dumpable': ctypes.CDLL(None).prctl(3, 0, 0, 0, 0), 'fds': fds, 'env': sorted(os.environ),
               'caps': [status[c] for c in ('CapInh', 'CapPrm', 'CapEff', 'CapAmb')]}, fh)
"""
STEP_SECRETS = {
    "FROSTLINE_MCP_RUN_AUTH": "delegated",
    "FROSTLINE_JOB_TOKEN": "t",
    "SSH_AUTH_SOCK": "/tmp/agent",
    "FROSTLINE_LAUNCH_SECRETS": "/tmp/s",
    "FROSTLINE_CALLER": "member",
}


def dumpable() -> int:
    return ctypes.CDLL(None).prctl(3, 0, 0, 0, 0)


class StepWorkers(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.report = self.root / "probe.json"
        # the step: its core marker, its secrets, an fd a careless spawn would hand on, and its own files (as enter_process names them)
        r, w = os.pipe()
        os.set_inheritable(w, True)
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        st = os.fstat(w)
        env = {G.CORE_NONDUMPABLE: "1", **STEP_SECRETS}
        for patcher in (
            mock.patch.dict(os.environ, env),
            mock.patch.object(G, "_STEP_IO", {f"{st.st_dev}:{st.st_ino}"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.spawned: list[subprocess.Popen] = []

    def probe_popen(
        self, module: types.ModuleType
    ) -> contextlib.AbstractContextManager[object]:
        real = cast("Any", subprocess.Popen)

        def launch(argv: list[str], **kw: object) -> subprocess.Popen:
            child = real(
                [sys.executable, "-B", "-c", PROBE, str(TOOLS), str(self.report)], **kw
            )
            self.spawned.append(child)
            child.wait(timeout=30)
            return child

        return mock.patch.object(module.subprocess, "Popen", side_effect=launch)

    def assert_clean_worker(self, kind: str) -> None:
        self.assertEqual(len(self.spawned), 1)
        got = json.loads(self.report.read_text())
        self.assertIsNone(got["refused"], got)
        self.assertEqual(
            got["dumpable"],
            1,
            f"the {kind} worker must be visible to its own account",
        )
        self.assertEqual(got["fds"], [0, 1, 2], got)
        self.assertEqual(got["caps"], ["0000000000000000"] * 4)
        self.assertFalse(set(STEP_SECRETS) & set(got["env"]), got["env"])
        self.assertNotIn(G.CORE_NONDUMPABLE, got["env"])
        self.assertNotIn(G.WORKER_ENV, got["env"])  # read once, by the worker itself

    def test_recorder(self) -> None:
        frames = self.root / "fb"
        frames.mkdir()
        args = SimpleNamespace(
            stop=False,
            region=None,
            seconds=5,
            scale="native",
            out=str(self.root / "take"),
            max_mb=1,
            background=True,
            raw=False,
            video=False,
            no_audio=True,
            layers=False,
            slowmo=None,
            strip=False,
            core_record_words=[],
            core_record_work=str(
                self.root / "work"
            ),  # the core's take: the path that hands the worker its private names
            core_record_instance="i1",
            core_record_session="s1",
        )
        with (
            self.probe_popen(F),
            mock.patch.object(F, "read_session_raw", return_value={"id": "s1"}),
            contextlib.suppress(Exception, SystemExit),
        ):  # the probe never writes frames
            F.cmd_record(
                args,
                session={
                    "id": "s1",
                    "run": str(self.root / "run"),
                    "frames": str(frames),
                },
            )
        self.assert_clean_worker("record")
        private = {"FROSTLINE_CORE_IO_DIR", "FROSTLINE_RECORD_INSTANCE"}
        got = json.loads(self.report.read_text())["env"]
        self.assertEqual(private & set(got), private, got)

    def test_cache_build(self) -> None:
        with (
            mock.patch.multiple(
                F,
                R=self.root,
                AGENT_ROOT=self.root,
                BG_RECORD=self.root / "bgcache.json",
                BG_WANT=self.root / "bgcache.want",
                BG_STARTING=self.root / "bgcache.starting",
                BG_HOLDER=self.root / "bgcache.holder",
                BG_LOCK=self.root / "bgcache.lock",
                INSTALLED=True,
                DEVICE=None,
                read_session=lambda: None,
                stored_sessions=lambda *_: {},
            ),
            mock.patch.object(F, "_bg_build_cpus", return_value=[0]),
            self.probe_popen(F),
        ):
            F._cache_spawn("Settings.app", "", why="test")
        self.assert_clean_worker("cache-build")

    def test_order_check(self) -> None:
        run = self.root / "run"
        run.mkdir()
        with (
            mock.patch.object(F, "readahead_dir", return_value=self.root),
            mock.patch.object(F, "INSTALLED", True),
            mock.patch.dict(os.environ, {"FROSTLINE_ORDER_CHECK": "async"}),
            self.probe_popen(F),
        ):
            got = F._order_check_spawn(
                {"id": "s1", "run": str(run)},
                SimpleNamespace(app="/x/A.app", variant=None),
            )
        self.assertEqual(got["state"], "checking")
        self.assert_clean_worker("order-check")


class RecorderStart(unittest.TestCase):
    """`_record-capture start` when its detached recorder ends at once: the step hands on what the recorder said (12-25: a caller
    was told "failed without saying why", with the reason in a field that `frostline run` drops)."""

    def start(self, code: str) -> dict[str, Any]:
        """the step's answer when the recorder in its place is `python -c CODE`; its refusal is raised"""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "fb").mkdir()
            args = F._parse_dispatch(
                ["record", str(root / "take"), "--seconds", "5", "--max-mb", "1"]
            )
            args.background, args.stop, args.status = True, False, False
            real = cast("Any", subprocess.Popen)

            def launch(_argv: list[str], **kw: object) -> subprocess.Popen:
                child = real([sys.executable, "-c", code], **kw)
                self.addCleanup(child.wait, 30)
                return child

            with mock.patch.object(F.subprocess, "Popen", side_effect=launch):
                return F.cmd_record(
                    args,
                    session={
                        "id": "s1",
                        "run": str(root / "run"),
                        "frames": str(root / "fb"),
                    },
                )

    def refused(self, code: str) -> F.Fail:
        with self.assertRaises(F.Fail) as caught:
            self.start(code)
        return caught.exception

    def test_the_recorders_own_answer_is_the_steps(self) -> None:
        said = json.dumps(
            {
                "ok": False,
                "error": "permission",
                "message": "The recording source session changed.",
                "next": "frostline status",
            }
        )
        got = self.refused(f"print({said!r}); raise SystemExit(4)")
        self.assertEqual(
            (got.kind, got.message, got.extra.get("next")),
            (
                "permission",
                "The recording source session changed.",
                "frostline status",
            ),
        )

    def test_a_plain_last_line_and_the_way_it_ended_are_said(self) -> None:
        got = self.refused(
            "print('a line before it', flush=True); raise SystemExit('frostline: step worker record refused: fd 5 is open')"
        )
        self.assertEqual(got.kind, "capture-start")
        self.assertIn("fd 5 is open", got.message)
        self.assertNotIn("a line before it", got.message)
        self.assertIn("exit 1", got.message)

    def test_a_class_that_is_not_on_the_list_is_not_handed_on(self) -> None:
        said = json.dumps({"ok": False, "error": "no-such-class", "message": "Why."})
        got = self.refused(f"print({said!r}); raise SystemExit(4)")
        self.assertEqual((got.kind, got.message), ("capture-start", "Why."))

    def test_a_recorder_that_was_killed_is_said_so(self) -> None:
        got = self.refused("import os; os.kill(os.getpid(), 9)")
        self.assertEqual(got.kind, "capture-start")
        self.assertIn("signal 9", got.message)

    def test_a_group_taken_from_the_account_is_said_before_a_start(self) -> None:
        held = [*os.getgroups(), 4_000_001]
        with mock.patch.object(G.os, "getgroups", return_value=held):
            got = self.refused("raise SystemExit('the recorder was started')")
        self.assertEqual(got.kind, "permission")
        self.assertIn("4000001", got.message)
        self.assertLess(len(got.message), 200)  # `frostline run` cuts there
        self.assertIn("systemctl --user restart frostline-core", got.extra["next"])

    def test_a_take_that_is_already_whole_has_started(self) -> None:
        got = self.start("pass")
        self.assertIs(got["ok"], True)
        self.assertIsNone(got["error"])


class WorkerCheck(unittest.TestCase):
    """the check itself, in a child at its exec (it reads the process's own fds and status)"""

    def run_probe(self, env: dict[str, str], **kw: object) -> dict:
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "probe.json"
            cast("Any", subprocess.run)(
                [sys.executable, "-B", "-c", PROBE, str(TOOLS), str(out)],
                env=env,
                check=True,
                timeout=30,
                **kw,
            )
            return json.loads(out.read_text())

    def clean_env(self, kind: str = "record") -> dict[str, str]:
        return {"PATH": os.environ.get("PATH", "/usr/bin"), G.WORKER_ENV: kind}

    def test_clean_worker_runs_dumpable(self) -> None:
        got = self.run_probe(
            self.clean_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL
        )
        self.assertIsNone(got["refused"])
        self.assertEqual(got["dumpable"], 1)

    def test_refusals(self) -> None:
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        st = os.fstat(w)
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        cases = {
            "secret environment FROSTLINE_MCP_RUN_AUTH": (
                {"FROSTLINE_MCP_RUN_AUTH": "x"},
                {},
            ),
            "secret environment MY_API_TOKEN": ({"MY_API_TOKEN": "x"}, {}),
            f"fd {w} is open": ({}, {"pass_fds": (w,)}),
            "fd 1 is one of the step's own files": (
                {G.STEP_IO_ENV: f"{st.st_dev}:{st.st_ino}"},
                {"stdout": w},
            ),
            "fd 1 is not /dev/null, a pipe or a file": ({}, {"stdout": a.fileno()}),
            "unknown step worker 'shell'": ({G.WORKER_ENV: "shell"}, {}),
        }
        for want, (extra, kw) in cases.items():
            with self.subTest(want=want):
                got = self.run_probe(
                    {**self.clean_env(), **extra}, stdin=subprocess.DEVNULL, **kw
                )
                self.assertIn(want, got["refused"] or "")

    def test_a_group_the_account_lacks_is_refused_by_the_worker_itself(self) -> None:
        # in this process: only root could give a child a group that its account lacks
        with (
            mock.patch.object(G, "_fd_ids", return_value={}),
            mock.patch.object(
                G.os, "getgroups", return_value=[*os.getgroups(), 4_000_001]
            ),
        ):
            got = G.worker_problem("record", self.clean_env())
        self.assertIn("holds groups [4000001] its account lacks", got or "")

    def test_each_worker_keeps_only_its_own_private_names(self) -> None:
        env = {**self.clean_env("cache-build"), "FROSTLINE_CORE_IO_DIR": "/x"}
        self.assertIn(
            "FROSTLINE_CORE_IO_DIR",
            self.run_probe(env, stdin=subprocess.DEVNULL)["refused"] or "",
        )
        self.assertIsNone(
            self.run_probe({**env, G.WORKER_ENV: "record"}, stdin=subprocess.DEVNULL)[
                "refused"
            ]
        )
        self.assertNotIn(
            "FROSTLINE_CORE_IO_DIR",
            G.worker_env("cache-build", {"FROSTLINE_CORE_IO_DIR": "/x"}),
        )
        with self.assertRaises(ValueError):
            G.worker_env("shell", {})

    def test_core_step_stays_non_dumpable_and_names_its_files(self) -> None:
        """a caller cannot make a core step a worker: the core marker wins, and the step names its own files for its workers"""
        env = {**self.clean_env(), G.CORE_NONDUMPABLE: "1"}
        code = (
            "import os, sys, ctypes; sys.path.insert(0, sys.argv[1]); import frostline_guard as G; G.enter_process(); "
            "print(ctypes.CDLL(None).prctl(3, 0, 0, 0, 0), ','.join(G._STEP_IO), G.WORKER_ENV in os.environ)"
        )
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        st = os.fstat(w)
        out = subprocess.run(
            [sys.executable, "-B", "-c", code, str(TOOLS)],
            env=env,
            stdout=w,
            stdin=subprocess.DEVNULL,
            timeout=30,
            check=True,
        )
        os.close(w)
        self.assertEqual(out.returncode, 0)
        flag, ids, kind_left = os.read(r, 65536).decode().split()
        self.assertEqual(flag, "0")
        self.assertIn(f"{st.st_dev}:{st.st_ino}", ids.split(","))
        self.assertEqual(kind_left, "False")

    def test_core_steps_with_different_stdio_share_warm_settings(self) -> None:
        """the step's own files reach only its workers, never its environment: two core steps with different pipes compute
        the same warm-pool launch environment (else no standby ever matches and every up is cold)"""
        env = {**self.clean_env(), G.CORE_NONDUMPABLE: "1", "FROSTLINE_HOME": "/kit"}
        env.pop(G.WORKER_ENV)
        code = (
            "import json, os, sys, types; sys.path.insert(0, sys.argv[1]); import frostline_guard as G; G.enter_process(); "
            "import frostline_warm_pool as W; "
            "fl = types.SimpleNamespace(_warm_kit_id=lambda: 'k', _warm_trust_digest=lambda: 't', host_timezone=lambda: 'UTC'); "
            "w = G.worker_env('cache-build', os.environ); "
            "sys.stderr.write(json.dumps([W._warm_env_settings(fl)['env_keys'], W._warm_env_settings(fl)['env'], "
            "G.STEP_IO_ENV in os.environ, w.get(G.STEP_IO_ENV, '')]))"
        )
        seen = []
        for _ in range(2):
            r, w = os.pipe()
            st = os.fstat(w)
            out = subprocess.run(
                [sys.executable, "-B", "-c", code, str(TOOLS)],
                env=env,
                stdout=w,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                timeout=30,
                check=True,
            )
            os.close(w)
            os.close(r)
            keys, digest, exported, given = json.loads(out.stderr)
            self.assertNotIn(G.STEP_IO_ENV, keys)
            self.assertFalse(
                exported, "the step's files must not be in its own environment"
            )
            self.assertIn(
                f"{st.st_dev}:{st.st_ino}",
                given.split(","),
                "its workers are still told the step's files",
            )
            seen.append(digest)
        self.assertEqual(seen[0], seen[1])

    def test_cli_checks_a_worker_before_it_loads(self) -> None:
        """the real entry point refuses a worker that holds an fd before it imports the CLI (exec left it dumpable)"""
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        out = subprocess.run(
            [
                sys.executable,
                "-B",
                "-X",
                "importtime",
                str(TOOLS / "frostline.py"),
                "version",
            ],
            env={**self.clean_env("cache-build")},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            pass_fds=(w,),
            timeout=60,
            text=True,
        )
        self.assertNotEqual(out.returncode, 0)
        self.assertIn(f"step worker cache-build refused: fd {w} is open", out.stderr)
        self.assertNotIn(
            "frostline_core",
            out.stderr,
            "the worker was checked only after the CLI loaded",
        )


if __name__ == "__main__":
    unittest.main()
