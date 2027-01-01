"""metal-16: `up --secret-arg` values never reach a Linux command line. Each secret position of the app arguments becomes
@fl-secret:<nonce>:<n> on every command line of the launch chain (/proc/<pid>/cmdline is readable by every account); the values
go to DisplayHost through a 0600 file in the prefix (frames/.fl-child-args), which launcher.c hands to the app's mldr in
__mldr_secret_argv, and mldr points the guest argv at them (Darling series D320). Without --secret-arg nothing changes.
Run: python3 -m unittest canon/stack/tools/tests/test_secret_args_channel.py"""

import argparse
import contextlib
import io
import json
import os
import re
import stat
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir
from test_runner_park_state import runner

M = runner()
VALUES = [
    "hunter2-app-pass",
    "42",
    "with space \"quoted\" 'single' café ☃\nsecond line",
]


def body() -> dict:
    """the core's launch secrets file for: --app-arg -p --secret-arg long --app-arg plain --secret-arg pin --secret-arg odd"""
    return {
        "env": {},
        "args": ["-p", VALUES[0], "plain", VALUES[1], VALUES[2]],
        "secret_args": {"1": "long", "3": "pin", "4": "odd"},
        "redact": {"long": VALUES[0], "pin": VALUES[1], "odd": VALUES[2]},
    }


class SecretArgsChannel(unittest.TestCase):
    def setUp(self) -> None:
        self.prefix = Path(scratch_dir(self.addCleanup))
        (self.prefix / "frames").mkdir()

    def place(self, b: dict | None = None) -> tuple:
        ls = M.parse_launch_secrets(b or body())
        env = {}
        return ls, env, M.place_secret_args(ls, str(self.prefix), env)

    def test_command_line_holds_placeholders_only(self) -> None:
        ls, env, args = self.place()
        nonce = ls["nonce"]
        self.assertRegex(nonce, r"\A[0-9a-f]{16}\Z")
        self.assertEqual(
            args,
            [
                "-p",
                f"@fl-secret:{nonce}:0",
                "plain",
                f"@fl-secret:{nonce}:1",
                f"@fl-secret:{nonce}:2",
            ],
        )
        text = json.dumps(args).replace(nonce, "")  # a random hex nonce may hold "42"
        for value in VALUES:
            self.assertNotIn(json.dumps(value)[1:-1], text)
        self.assertEqual(env, {"FROSTLINE_SECRET_ARGS_FILE": "/frames/.fl-child-args"})

    def test_values_file_is_private_and_hex(self) -> None:
        ls, _, _ = self.place()
        f = self.prefix / "frames/.fl-child-args"
        st = f.lstat()
        self.assertTrue(stat.S_ISREG(st.st_mode))
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)
        lines = f.read_text().split("\n")
        self.assertEqual(lines[0], ls["nonce"])
        self.assertEqual(lines[1:], [v.encode().hex() for v in VALUES] + [""])
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]*", x) for x in lines))

    def test_each_launch_has_its_own_nonce(self) -> None:
        a = self.place()[0]["nonce"]
        os.unlink(self.prefix / "frames/.fl-child-args")
        self.assertNotEqual(a, self.place()[0]["nonce"])

    def test_a_planted_link_is_never_followed(self) -> None:
        target = self.prefix / "outside"
        target.write_text("keep")
        os.symlink(target, self.prefix / "frames/.fl-child-args")
        self.place()
        self.assertEqual(target.read_text(), "keep")
        self.assertTrue(
            stat.S_ISREG((self.prefix / "frames/.fl-child-args").lstat().st_mode)
        )

    def test_a_relaunch_generation_gets_the_same_values_again(self) -> None:
        ls, _, args = self.place()
        first = (self.prefix / "frames/.fl-child-args").read_bytes()
        os.unlink(
            self.prefix / "frames/.fl-child-args"
        )  # launcher.c removed it; the next generation has a new frames/
        M.write_child_args(str(self.prefix), ls)
        self.assertEqual((self.prefix / "frames/.fl-child-args").read_bytes(), first)

    def test_direct_exec_gets_the_mldr_variable_only_in_its_own_environment(
        self,
    ) -> None:
        ls, _, _ = self.place()
        env = {"A": "1"}
        direct = M.secret_exec_env(env, ls)
        self.assertEqual(env, {"A": "1"})
        self.assertEqual(
            direct["__mldr_secret_argv"],
            ls["nonce"] + ":" + ",".join(v.encode().hex() for v in VALUES),
        )
        self.assertIs(
            M.secret_exec_env(env, M.parse_launch_secrets({"args": ["-p", "x"]})), env
        )

    def test_without_secret_args_nothing_changes(self) -> None:
        for b in ({"env": {}, "args": None}, {"env": {}, "args": ["-p", "x"]}):
            with self.subTest(b=b):
                ls, env, args = self.place(b)
                self.assertEqual(args, b["args"] or [])
                self.assertEqual(env, {})
                self.assertNotIn("nonce", ls)
                self.assertFalse((self.prefix / "frames/.fl-child-args").exists())

    def test_a_nul_in_a_value_is_refused(self) -> None:
        b = body()
        b["args"][1] = "a\0b"
        with self.assertRaisesRegex(RuntimeError, "NUL") as cm:
            self.place(b)
        self.assertNotIn("a\0b", str(cm.exception))

    def test_records_mask_the_placeholders_by_name(self) -> None:
        ls, env, args = self.place()
        app_arguments = ["-AppleTextDirection", "NO"]
        ls["app_offset"] = len(app_arguments)
        app_arguments += args
        for argv in (
            ["mldr", "App", *app_arguments],
            [
                "python3",
                "guard.py",
                "--",
                "mldr",
                "DisplayHost",
                "mldr",
                "App",
                "sock",
                "/p",
                *app_arguments,
            ],
            # the fallback (no contiguous copy of the app arguments, e.g. an XCTest argv rewrite)
            ["mldr", "App", "-x", *args],
        ):
            with self.subTest(argv=argv[:3]):
                run = Path(scratch_dir(self.addCleanup))
                record = {
                    "launch": {"argv": argv, "env": env},
                    "app_arguments_extra": M.recorded_launch_args(ls),
                }
                ls["argv_mask"] = M.secret_argv_mask(argv, app_arguments, ls)
                save = M.record_writer(
                    record,
                    argparse.Namespace(full_record=False),
                    run,
                    ls,
                    lambda: str(self.prefix),
                )[3]
                save()
                text = (run / "result.json").read_text()
                self.assertNotIn("@fl-secret:", text)
                for value in VALUES:
                    self.assertNotIn(json.dumps(value)[1:-1], text)
                    self.assertNotIn(value.encode().hex(), text)
                saved = json.loads(text)
                self.assertEqual(
                    saved["app_arguments_extra"],
                    ["-p", "<secret:long>", "plain", "<secret:pin>", "<secret:odd>"],
                )
                self.assertEqual(
                    saved["launch"]["argv"][-5:],
                    ["-p", "<secret:long>", "plain", "<secret:pin>", "<secret:odd>"],
                )


class XctLaunchRecord(unittest.TestCase):
    """metal-16 (AUDIT-spawn-env-dumps side note): result.json's xct_launch.env kept every FROSTLINE_CHILD_ENV_* value (XCTest
    TestingEnvironmentVariables, a caller's child environment) verbatim. It keeps them as <n bytes>, as the jobs' spawn-env
    dumps do (runtime/arm-display/spawn_env_dump.h); the other recorded variables stay as they are."""

    def test_child_env_values_are_recorded_by_length(self) -> None:
        record = {}
        env = {"SIMULATOR_ROOT": "/sim", "DYLD_ROOT_PATH": "/sim", "TZ": "UTC"}
        xct = {
            "mode": "hosted",
            "env": {"XCTestConfigurationFilePath": "@APP@/x.xctestconfiguration"},
            "child_env": {
                "API_TOKEN": "hunter2-caf\u00e9",
                "DYLD_INSERT_LIBRARIES": "@SIMROOT@/inject.dylib",
            },
        }
        argv = M.configure_xct_launch(
            xct,
            ["mldr", "/apps/App.app/App"],
            env,
            Path("/apps/App.app"),
            "App",
            True,
            Path("/apps/Tests.xctest"),
            record,
        )
        self.assertEqual(argv, ["mldr", "/apps/App.app/App"])
        self.assertEqual(
            env["FROSTLINE_CHILD_ENV_API_TOKEN"],
            "hunter2-caf\u00e9",
            "the launch itself keeps the value",
        )
        kept = record["xct_launch"]["env"]
        self.assertNotIn("hunter2", json.dumps(kept))
        self.assertEqual(
            kept["FROSTLINE_CHILD_ENV_API_TOKEN"], "<13 bytes>"
        )  # UTF-8 bytes, as strlen counts them
        self.assertEqual(
            kept["FROSTLINE_CHILD_ENV_DYLD_INSERT_LIBRARIES"],
            f"<{len('/sim/inject.dylib')} bytes>",
        )
        self.assertEqual(
            kept["FROSTLINE_CHILD_ENV_XCTestBundlePath"],
            f"<{len('/Volumes/SystemRoot/apps/Tests.xctest')} bytes>",
        )
        self.assertEqual(
            kept["XCTestConfigurationFilePath"],
            "/Volumes/SystemRoot/apps/App.app/x.xctestconfiguration",
        )
        self.assertEqual((kept["DYLD_ROOT_PATH"], kept["TZ"]), ("/sim", "UTC"))

    def test_the_launch_itself_is_recorded_the_same_way(self) -> None:
        """result.json's launch.env, at the start and after a relaunch; the runner's copy and `frostline exec`'s stay whole"""
        run, control = (
            Path(scratch_dir(self.addCleanup)),
            Path(scratch_dir(self.addCleanup)),
        )
        value = "hunter2-caf\u00e9"
        env = {"SIMULATOR_ROOT": "/sim", "FROSTLINE_CHILD_ENV_API_TOKEN": value}
        record: dict[str, Any] = {"launch": {"argv": ["mldr", "App"], "env": env}}
        save = M.record_writer(
            record,
            argparse.Namespace(full_record=False),
            run,
            M.parse_launch_secrets({"env": {}, "args": None}),
            lambda: "/p",
        )[3]
        for generation in (1, 2):
            with self.subTest(generation=generation):
                env["__mldr_ptracer"] = f"{generation}:9"
                M.control_launch_write(control, ["mldr", "App"], env, True)
                save()
                kept = json.loads((run / "result.json").read_text())["launch"]
                self.assertEqual(
                    kept["env"],
                    {
                        "SIMULATOR_ROOT": "/sim",
                        "FROSTLINE_CHILD_ENV_API_TOKEN": "<13 bytes>",
                        "__mldr_ptracer": f"{generation}:9",
                    },
                )
                self.assertEqual(kept["argv"], ["mldr", "App"])
                for path in run.rglob("*"):
                    self.assertNotIn("hunter2", path.read_text())
                self.assertEqual(env["FROSTLINE_CHILD_ENV_API_TOKEN"], value)
                copy = json.loads((control / "launch.json").read_text())
                self.assertEqual(copy["env"], env)


class SecretEnvEveryGeneration(unittest.TestCase):
    """metal-16: `--secret-env` values reach every generation. launcher.c removes frames/.fl-child-env once it has read it,
    and a relaunch starts a new frames/, so the runner writes the file again for each generation, as it does .fl-child-args.
    (Before, the runner's frames/ seed had captured the file at start and restored it each generation; see FramesSeed.)"""

    def setUp(self) -> None:
        self.prefix = Path(scratch_dir(self.addCleanup))
        (self.prefix / "frames").mkdir()

    def test_each_generation_gets_the_file_again(self) -> None:
        ls = M.parse_launch_secrets(
            {"env": {"API_TOKEN": "hunter2-env", "B": "x y"}, "args": None}
        )
        self.assertEqual(
            M.write_child_env(str(self.prefix), ls), "/frames/.fl-child-env"
        )
        f = self.prefix / "frames/.fl-child-env"
        first = f.read_bytes()
        self.assertEqual(first, b"API_TOKEN\thunter2-env\nB\tx y\n")
        self.assertEqual(stat.S_IMODE(f.lstat().st_mode), 0o600)
        f.unlink()  # launcher.c removed it; the next generation has a new frames/
        M.write_child_env(str(self.prefix), ls)
        self.assertEqual(f.read_bytes(), first)

    def test_a_planted_link_is_never_followed(self) -> None:
        target = self.prefix / "outside"
        target.write_text("keep")
        os.symlink(target, self.prefix / "frames/.fl-child-env")
        M.write_child_env(
            str(self.prefix), M.parse_launch_secrets({"env": {"A": "v"}, "args": None})
        )
        self.assertEqual(target.read_text(), "keep")
        self.assertTrue(
            stat.S_ISREG((self.prefix / "frames/.fl-child-env").lstat().st_mode)
        )

    def test_a_line_break_or_tab_is_refused(self) -> None:
        for bad in ("a\nb", "a\tb", "a\0b"):
            with (
                self.subTest(bad=repr(bad)),
                self.assertRaisesRegex(RuntimeError, "newline, tab or NUL"),
            ):
                M.write_child_env(
                    str(self.prefix),
                    M.parse_launch_secrets({"env": {"A": bad}, "args": None}),
                )

    def test_no_docstring_claims_a_lost_value(self) -> None:
        # REV r2: the "relaunched app ran without them" finding was wrong (the frames seed restored the file)
        self.assertFalse(
            "ran\n    without them" in Path(M.__file__).read_text(), "the old claim"
        )
        self.assertNotIn("without them", M.write_child_env.__doc__ or "")

    def test_the_generation_loop_writes_both_files(self) -> None:
        source = Path(M.__file__).read_text()
        loop = source[
            source.index("archive_dir(prefix, frames_dir, 'frames.g%d' % generation)") :
        ]
        loop = loop[: loop.index("generation += 1")]
        self.assertIn("write_child_env(prefix, ", loop)
        self.assertIn("write_child_args(prefix, ", loop)


class FramesSeed(unittest.TestCase):
    """REV F1 / SEC L1: the runner's frames/ seed (restored into every new frames/) never holds a secrets file, both files
    go before a generation's frames/ is archived and when the runner ends, and .fl-child-env is written only for a launch
    through DisplayHost (nothing else reads it)."""

    def setUp(self) -> None:
        self.prefix = Path(scratch_dir(self.addCleanup))
        (self.prefix / "frames").mkdir()
        self.source = Path(M.__file__).read_text()

    def test_the_seed_never_holds_a_secrets_file(self) -> None:
        frames = self.prefix / "frames"
        (frames / "statusbar").write_bytes(b"host data")
        ls = M.parse_launch_secrets({"env": {"A": "hunter2-env"}, "args": None})
        M.write_child_env(str(self.prefix), ls)
        M.write_child_args(str(self.prefix), dict(body_secrets(), nonce="0" * 16))
        self.assertEqual(M.seed_frames(frames), {"statusbar": b"host data"})

    def test_remove_child_secret_files(self) -> None:
        frames = self.prefix / "frames"
        M.write_child_env(
            str(self.prefix), M.parse_launch_secrets({"env": {"A": "v"}, "args": None})
        )
        (frames / ".fl-child-args").write_text("x")
        (frames / "keep").write_text("k")
        M.remove_child_secret_files(str(self.prefix))
        self.assertEqual(sorted(p.name for p in frames.iterdir()), ["keep"])
        M.remove_child_secret_files(str(self.prefix))  # nothing there: no error

    def test_the_runner_seeds_frames_through_seed_frames(self) -> None:
        self.assertTrue("seeded = seed_frames(" in self.source, "seed_frames unused")
        self.assertFalse(
            "seeded = {p.name: p.read_bytes()" in self.source, "an unfiltered seed"
        )

    def test_both_files_go_before_each_archive_and_at_the_end(self) -> None:
        for anchor in (
            "archive_dir(prefix, frames_dir, 'frames.g%d' % generation)",
            "archive_dir(prefix, frames, 'frames.standby')",
        ):
            before = self.source[: self.source.index(anchor)]
            self.assertTrue(
                "remove_child_secret_files(prefix)" in before[-300:], anchor
            )
        end = self.source[self.source.index("def _runner_end(S):") :]
        end = end[: end.index("\ndef ")]
        self.assertTrue(
            "remove_child_secret_files(" in end, "_runner_end keeps the files"
        )

    def test_env_file_only_through_display_host(self) -> None:
        main_block = self.source[self.source.index("if launch_secrets['env']") :].split(
            "\n", 1
        )[0]
        self.assertIn("guard_guest_launch", main_block)
        loop = self.source[
            self.source.index(
                "archive_dir(prefix, frames_dir, 'frames.g%d' % generation)"
            ) :
        ]
        loop = loop[: loop.index("generation += 1")]
        line = loop[: loop.index("write_child_env(prefix, ")].rsplit("if ", 1)[1]
        self.assertIn("bootstrap is not None", line)


def body_secrets() -> dict:
    ls = M.parse_launch_secrets(body())
    return ls


class SecretArgsLimits(unittest.TestCase):
    """REV F3: launcher.c refuses a values file of 96 KiB or more, or more than 4096 values (secret_args_file.h), and the
    app then fails to start after its build. run.py refuses such a launch first, before anything is built or run, with a
    message that names the limit and no value. The limits live once in run.py and match the header."""

    @staticmethod
    def ls(values: list) -> dict:
        return M.parse_launch_secrets(
            {
                "env": {},
                "args": values,
                "secret_args": {str(i): f"s{i}" for i in range(len(values))},
                "redact": {},
            }
        )

    def test_the_limits_match_launcher_c(self) -> None:
        header = (
            Path(M.__file__).resolve().parents[1] / "arm-display/secret_args_file.h"
        ).read_text()
        self.assertIn("#define SECRET_ARGS_FILE_MAX_BYTES (96 * 1024)", header)
        self.assertIn("#define SECRET_ARGS_FILE_MAX_VALUES 4096", header)
        self.assertEqual(M.SECRET_ARGS_FILE_MAX_BYTES, 96 * 1024)
        self.assertEqual(M.SECRET_ARGS_MAX_VALUES, 4096)

    def test_the_size_bound(self) -> None:
        # the file: the nonce line (17 bytes), then 2 hex digits per byte and a newline per value; below 96 KiB
        M.check_secret_args_size(self.ls(["x" * 49142]))  # 98302 bytes
        big = "y" * 49143  # 98304 bytes
        with self.assertRaisesRegex(RuntimeError, "96 KiB") as caught:
            M.check_secret_args_size(self.ls([big]))
        self.assertNotIn("yyyy", str(caught.exception))
        self.assertIn("98304", str(caught.exception))

    def test_the_count_bound(self) -> None:
        M.check_secret_args_size(self.ls(["a"] * 4096))
        with self.assertRaisesRegex(RuntimeError, "4097 --secret-arg values"):
            M.check_secret_args_size(self.ls(["a"] * 4097))

    def test_without_secret_args_nothing_is_checked(self) -> None:
        M.check_secret_args_size(M.parse_launch_secrets({"env": {}, "args": None}))
        M.check_secret_args_size(
            M.parse_launch_secrets({"env": {}, "args": ["z" * 200000]})
        )

    def test_main_refuses_before_anything_is_built(self) -> None:
        source = Path(M.__file__).read_text()
        main = source[source.index("def main(config=DEFAULT_CONFIG):") :]
        self.assertLess(
            main.index("check_secret_args_size(launch_secrets)"),
            main.index("if args.dev_overlay_snapshot is not None:"),
        )


class NoCoreDumpWithSecrets(unittest.TestCase):
    """SEC L3: a launch with any --secret-arg or --secret-env value runs the app chain (guest guard, DisplayHost or the
    device host, the app's mldr) with RLIMIT_CORE 0, soft and hard, so no Linux core file of a process that held the
    values is written. A launch without secrets keeps its limits as they were."""

    def test_a_secret_launch_gets_core_size_zero(self) -> None:
        _, app = M.launch_limits("0-3", 4096)
        for secrets_body in (
            body(),
            {"env": {"API_TOKEN": "hunter2-env"}, "args": None},
        ):
            limits = M.app_limits_for(app, M.parse_launch_secrets(secrets_body))
            self.assertIn("--core=0", limits)
            self.assertLess(limits.index("prlimit"), limits.index("--core=0"))
            self.assertLess(limits.index("--core=0"), limits.index("--"))
            self.assertEqual([a for a in limits if a != "--core=0"], app)

    def test_a_launch_without_secrets_is_unchanged(self) -> None:
        _, app = M.launch_limits("0-3", 4096)
        for plain in (
            {"env": {}, "args": None},
            {"env": {}, "args": ["-p", "plain"]},
        ):
            self.assertEqual(M.app_limits_for(app, M.parse_launch_secrets(plain)), app)

    def test_main_applies_it_before_the_app_command_line(self) -> None:
        source = Path(M.__file__).read_text()
        main = source[source.index("def main(config=DEFAULT_CONFIG):") :]
        applied = main.index("APP_LIMITS = app_limits_for(APP_LIMITS, launch_secrets)")
        self.assertLess(
            main.index("launch_secrets = parse_launch_secrets(body)"), applied
        )
        self.assertLess(applied, main.index("argv = APP_LIMITS + "))


class ChildSecretFilesAfterAKill(unittest.TestCase):
    """SEC r2 finding 1: the runner may die before it removes frames/.fl-child-* (SIGKILL by `down`, SIGTERM at the run-time
    limit, a kill during the device stop). The launch unit's after-stop cleanup (frostline_tree.py cleanup, an ExecStopPost)
    removes both from the run's prefix: only those two names, never through a link, a missing one is fine. The runner also
    removes them when each generation ends, and as the first step of _runner_end."""

    def setUp(self) -> None:
        import importlib.util
        import sys

        tools = Path(M.__file__).resolve().parents[2] / "canon/stack/tools"
        sys.path.insert(0, str(tools))
        self.addCleanup(sys.path.remove, str(tools))
        spec = importlib.util.spec_from_file_location(
            "frostline_tree_t", tools / "frostline_tree.py"
        )
        assert spec is not None and spec.loader is not None
        self.tree: Any = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tree)
        self.root = Path(scratch_dir(self.addCleanup))
        self.state = self.root / "state"
        (self.state / "control-socket").mkdir(parents=True)
        self.prefix = self.state / "dn-12345678/p"
        (self.prefix / "frames").mkdir(parents=True)

    def test_cleanup_removes_only_the_two_files(self) -> None:
        frames = self.prefix / "frames"
        for name in (".fl-child-args", ".fl-child-env", "keep", ".fl-child-other"):
            (frames / name).write_text("x")
        self.tree.cleanup(self.state, self.root / "ctl", self.prefix)
        self.assertEqual(
            sorted(p.name for p in frames.iterdir()), [".fl-child-other", "keep"]
        )
        self.tree.cleanup(self.state, self.root / "ctl", self.prefix)  # ENOENT: fine

    def test_cleanup_never_follows_a_link(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / ".fl-child-env").write_text("keep")
        target = self.root / "target"
        target.write_text("keep")
        os.symlink(target, self.prefix / "frames/.fl-child-args")
        self.tree.cleanup(self.state, self.root / "ctl", self.prefix)
        self.assertFalse(os.path.lexists(self.prefix / "frames/.fl-child-args"))
        self.assertEqual(target.read_text(), "keep")
        (self.prefix / "frames").rmdir()
        os.symlink(outside, self.prefix / "frames")
        self.tree.cleanup(self.state, self.root / "ctl", self.prefix)
        self.assertEqual((outside / ".fl-child-env").read_text(), "keep")

    def test_cleanup_without_a_prefix_is_unchanged(self) -> None:
        self.tree.cleanup(self.state, self.root / "ctl")

    def test_cleanup_removes_what_only_a_running_launch_needs(self) -> None:
        """the launcher's child environment, the copy for `frostline exec` and a parked runner's state; no other run's"""
        ctl, run, other = (
            self.root / "ctl",
            "20270101T000000Z-0a1b",
            "20270101T000000Z-0a1c",
        )
        (ctl / "tmp").mkdir(parents=True)
        plan = {"argv": ["python3", "run.py", "--run-name", run]}
        (ctl / "launch.json").write_text(json.dumps(plan))
        (ctl / "tmp/child-env.json").write_text("hunter2")
        for name in (run, other):
            folder = self.state / "control" / name
            folder.mkdir(parents=True)
            for file in ("launch.json", "runner-park-1.pickle", "runner-park.json"):
                (folder / file).write_text("hunter2")
        self.tree.cleanup(self.state, ctl, self.prefix)
        self.assertEqual(list((ctl / "tmp").iterdir()), [])
        self.assertTrue((ctl / "launch.json").exists(), "the plan has no value")
        left = {
            name: sorted(p.name for p in (self.state / "control" / name).iterdir())
            for name in (run, other)
        }
        self.assertEqual(
            left,
            {
                run: ["runner-park.json"],
                other: ["launch.json", "runner-park-1.pickle", "runner-park.json"],
            },
        )
        self.tree.cleanup(self.state, ctl, self.prefix)  # again: fine

    def ended_launches(self) -> dict[str, tuple[Path, Path]]:
        """three launches: one ended, one whose unit is alive, one that was made just now -> their two files"""
        made = {}
        for n, name in enumerate(("ended", "alive", "new")):
            ctl = self.state / f"controller-runs/app-h85-I-20270101T00000{n}Z-0a1b2c"
            run = f"20270101T00000{n}Z-0a1b"
            (ctl / "tmp").mkdir(parents=True)
            (self.state / "control" / run).mkdir(parents=True)
            plan = {"argv": ["run.py", "--run-name", run]}
            (ctl / "launch.json").write_text(json.dumps(plan))
            files = (
                ctl / "tmp/child-env.json",
                self.state / f"control/{run}/launch.json",
            )
            for file in files:
                file.write_text("hunter2")
            if name != "new":
                os.utime(ctl, (1, 1))
            made[name] = files
        return made

    def units(self, script: str) -> None:
        """a systemctl of the test's own, first on PATH"""
        tool = self.root / "bin/systemctl"
        tool.parent.mkdir()
        tool.write_text("#!/bin/sh\n" + script)
        tool.chmod(0o755)
        path = f"{tool.parent}:{os.environ['PATH']}"
        self.enterContext(mock.patch.dict(os.environ, PATH=path))

    def test_after_an_update_only_ended_launches_are_cleaned(self) -> None:
        import frostline_unit

        made = self.ended_launches()
        unit = "ios-linux-app-h85-I-20270101T000001Z-0a1b2c.service"
        self.units(f'echo "{unit} loaded active running x"\n')
        outside = self.root / "outside/tmp"
        outside.mkdir(parents=True)
        (outside / "child-env.json").write_text("keep")
        link = self.state / "controller-runs/app-h85-I-20270101T000009Z-0a1b2c"
        os.symlink(outside.parent, link)
        self.assertEqual(frostline_unit.cleanup_ended(self.state), 1)
        left = {name: [f.exists() for f in files] for name, files in made.items()}
        self.assertEqual(
            left, {"ended": [False, False], "alive": [True, True], "new": [True, True]}
        )
        self.assertEqual((outside / "child-env.json").read_text(), "keep")
        self.assertEqual(frostline_unit.cleanup_ended(self.state), 0)

    def test_nothing_goes_when_the_units_cannot_be_read(self) -> None:
        import frostline_unit

        made = self.ended_launches()
        self.units("exit 1\n")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(frostline_unit.main(["ended", str(self.state)]), 1)
        self.assertTrue(all(f.exists() for files in made.values() for f in files))

    def test_cleanup_takes_no_other_folder_for_a_run(self) -> None:
        ctl, outside = self.root / "ctl", self.root / "outside"
        ctl.mkdir()
        outside.mkdir()
        (outside / "launch.json").write_text("keep")
        (self.state / "control").mkdir()
        link = "20270101T000000Z-0a1b"
        os.symlink(outside, self.state / "control" / link)
        for name in ("../../outside", link, 7, None):
            with self.subTest(name=name):
                plan = {"argv": ["run.py", "--run-name", name]}
                (ctl / "launch.json").write_text(json.dumps(plan))
                self.tree.cleanup(self.state, ctl, self.prefix)
                self.assertEqual((outside / "launch.json").read_text(), "keep")

    def test_the_runner_removes_them_at_each_generation_end(self) -> None:
        source = Path(M.__file__).read_text()
        end = source.index(
            "'relaunch_request': relaunch and relaunch['request'], 'start_hang_killed': gen_hang})"
        )
        after = source[end:]
        self.assertTrue(
            after.split("\n", 2)[1]
            .strip()
            .startswith("remove_child_secret_files(prefix)"),
            "the generation's end",
        )

    def test_runner_end_removes_them_first(self) -> None:
        import ast

        tree = ast.parse(Path(M.__file__).read_text())
        end = next(
            f
            for f in ast.walk(tree)
            if isinstance(f, ast.FunctionDef) and f.name == "_runner_end"
        )
        first = end.body[1]  # after the docstring
        assert isinstance(first, ast.Try), first  # a failure there never skips the rest
        self.assertIn(
            "remove_child_secret_files", " ".join(map(ast.unparse, first.body))
        )
        self.assertTrue(first.handlers or first.finalbody)


if __name__ == "__main__":
    unittest.main()
