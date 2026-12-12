"""lab_down.sh, the lab route's stop: it runs the tree's prebuilt frostline-core (TREE/lab-core, stamped by lab_core.sh) after
checking it is this tree's, and runs its one-shot `stop` on the tree's state and runs (go/cli/labstop tests the stop itself). It
never builds: labs have no Go. Run: cd canon/stack/tools && python3 -m unittest tests.test_lab_down_sh"""

import hashlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
SCRIPT = TOOLS / "lab_down.sh"
LAB_CORE = TOOLS / "lab_core.sh"

# the tree's shipped core: it notes the words it was run with and where it ran from, and answers ok
CORE = """#!/usr/bin/env bash
printf "%s\\n" "$@" > "$ARGS_OUT"
[ -z "${RAN_AT:-}" ] || printf '%s' "$0" > "$RAN_AT"
echo '{"ok":true}'
"""


class LabDownTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.tree = self.tmp / "tree"
        tools = self.tree / "stack/tools"
        tools.mkdir(parents=True)
        shutil.copy(SCRIPT, tools / "lab_down.sh")
        shutil.copy(LAB_CORE, tools / "lab_core.sh")
        (self.tree / "go/cmd/frostline-core").mkdir(parents=True)
        (self.tree / "go/cmd/frostline-core/main.go").write_text("package main\n")
        (self.tree / "go/go.mod").write_text("module frostline\n")
        self.state = self.tmp / "state"
        self.args = self.tmp / "args"
        self.private = (
            self.tmp / "xdg"
        )  # the caller's XDG_RUNTIME_DIR: never the test runner's own
        self.private.mkdir(mode=0o700)

    def environ(self, **env: str) -> dict[str, str]:
        return {
            **os.environ,
            "FROSTLINE_STATE": str(self.state),
            "XDG_RUNTIME_DIR": str(self.private),
            "HOME": str(self.tmp / "home"),
            "ARGS_OUT": str(self.args),
            **env,
        }

    def ship(self, body: str = CORE) -> Path:
        """The tree's prebuilt core and its stamp, as `lab_core.sh build` writes them (go/ as it is now, the binary's digest)."""
        core = self.tree / "lab-core/frostline-core"
        core.parent.mkdir(exist_ok=True)
        core.write_text(body)
        core.chmod(0o755)
        source = subprocess.run(
            ["bash", str(LAB_CORE), "source", str(self.tree)], capture_output=True, text=True, check=True
        ).stdout.strip()  # fmt: skip
        binary = hashlib.sha256(core.read_bytes()).hexdigest()
        (core.parent / "frostline-core.stamp").write_text(
            f"source {source}\nbinary {binary}\n"
        )
        return core

    def run_it(self, *argv: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(self.tree / "stack/tools/lab_down.sh"), *argv],
            env=self.environ(**env),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            stdin=subprocess.DEVNULL,
        )

    def test_it_runs_the_trees_own_core_on_the_trees_state_and_runs(self) -> None:
        self.ship()
        done = self.run_it("--session", "s1")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {"ok": True})
        self.assertEqual(
            self.args.read_text().split("\n")[:-1],
            [
                "stop",
                "--state",
                str(self.state),
                "--runs",
                str(self.tree / "stack/runs"),
                "--session",
                "s1",
            ],
        )
        self.assertEqual(
            list(self.private.iterdir()), []
        )  # the call's own copy is gone with it
        self.assertFalse(
            (self.state / "tmp").exists()
        )  # nothing is put in the state's tmp

    def test_it_never_builds_even_where_go_is(self) -> None:
        # a `go` on PATH is never run: the shipped core is the only core
        self.ship()
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        ran = self.tmp / "go-ran"
        (bin_dir / "go").write_text(f'#!/usr/bin/env bash\ntouch "{ran}"\n')
        (bin_dir / "go").chmod(0o755)
        done = self.run_it(PATH=f"{bin_dir}:{os.environ['PATH']}")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(ran.exists())

    def refused(self, done: subprocess.CompletedProcess[str], why: str) -> None:
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertEqual(len(done.stdout.splitlines()), 1, done.stdout)
        answer = json.loads(done.stdout)
        self.assertEqual((answer["ok"], answer["error"]), (False, "internal"))
        self.assertIn(why, answer["message"])
        self.assertIn("lab_core.sh build", answer["message"])  # it names the fix
        self.assertFalse(self.args.exists())  # no core ran
        self.assertEqual(list(self.private.iterdir()), [])

    def test_a_tree_with_no_prebuilt_core_is_refused_naming_the_fix(self) -> None:
        self.refused(self.run_it(), "no prebuilt frostline-core")

    def test_a_core_that_is_not_the_one_the_stamp_names_is_refused(self) -> None:
        core = self.ship()
        core.write_text(CORE + "# another build\n")
        self.refused(self.run_it(), "not the one the stamp names")

    def test_a_core_built_from_other_go_sources_is_refused(self) -> None:
        self.ship()
        (self.tree / "go/cmd/frostline-core/main.go").write_text(
            "package main // changed\n"
        )
        self.refused(self.run_it(), "go sources changed since the build")

    def test_a_core_with_no_stamp_is_refused(self) -> None:
        self.ship()
        (self.tree / "lab-core/frostline-core.stamp").unlink()
        self.refused(self.run_it(), "no stamp")

    def test_a_core_that_is_a_link_is_refused(self) -> None:
        core = self.ship()
        real = self.tmp / "elsewhere-core"
        core.rename(real)
        core.symlink_to(real)
        self.refused(self.run_it(), "no prebuilt frostline-core")

    def test_a_go_folder_that_is_a_link_is_refused(self) -> None:
        self.ship()
        real = self.tmp / "elsewhere-go"
        (self.tree / "go").rename(real)
        (self.tree / "go").symlink_to(real)
        self.refused(self.run_it(), "no go folder")

    def test_a_stamp_that_is_a_link_is_refused(self) -> None:
        self.ship()
        stamp = self.tree / "lab-core/frostline-core.stamp"
        real = self.tmp / "elsewhere-stamp"
        stamp.rename(real)
        stamp.symlink_to(real)
        self.refused(self.run_it(), "no stamp")

    def test_a_lab_core_folder_that_is_a_link_is_refused(self) -> None:
        self.ship()
        real = self.tmp / "elsewhere-lab-core"
        (self.tree / "lab-core").rename(real)
        (self.tree / "lab-core").symlink_to(real)
        self.refused(self.run_it(), "no prebuilt frostline-core")

    def test_a_core_that_is_a_fifo_is_refused_without_waiting(self) -> None:
        core = self.ship()
        core.unlink()
        os.mkfifo(core)
        self.refused(self.run_it(), "no prebuilt frostline-core")

    def test_a_linked_go_file_outside_testdata_is_refused(self) -> None:
        # go build compiles a linked .go file; the digest cannot see what it points at, so the tree is refused
        self.ship()
        outside = self.tmp / "planted.go"
        outside.write_text("package main\n")
        (self.tree / "go/cmd/frostline-core/planted.go").symlink_to(outside)
        self.refused(self.run_it(), "link outside a testdata folder")

    def test_an_unreadable_go_file_is_said_as_such(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root reads every file")
        self.ship()
        main = self.tree / "go/cmd/frostline-core/main.go"
        main.chmod(0)
        self.addCleanup(main.chmod, 0o644)
        self.refused(self.run_it(), "a file under go/ cannot be read")

    def test_a_stamp_field_counts_only_at_the_start_of_its_line(self) -> None:
        core = self.ship()
        stamp = core.parent / "frostline-core.stamp"
        right = hashlib.sha256(core.read_bytes()).hexdigest()
        lines = stamp.read_text().replace(f"binary {right}", "binary " + "0" * 64)
        stamp.write_text(f"# binary {right}\n" + lines)
        self.refused(self.run_it(), "not the one the stamp names")

    def test_the_private_copy_is_checked_not_the_shipped_file(self) -> None:
        # the shipped file is swapped back to the stamped bytes after the copy and before the check: the copy is what runs, so the
        # copy is what is checked, and its bytes are not the stamp's
        core = self.ship()
        good = core.read_text()
        core.write_text(CORE + "# another build\n")
        lab_core = self.tree / "stack/tools/lab_core.sh"
        head, rest = lab_core.read_text().split("\n", 1)
        swap = 'printf "%s" "$GOOD_CORE" > "$tree/lab-core/frostline-core"'  # lab_down.sh sources this file after the copy
        lab_core.write_text(f"{head}\n{swap}\n{rest}")
        self.refused(self.run_it(GOOD_CORE=good), "not the one the stamp names")
        self.assertEqual(core.read_text(), good)  # the swap did happen

    def test_the_core_runs_from_a_private_copy_never_from_the_guests_tmp(
        self,
    ) -> None:
        # the state's tmp is a root a launch grants its guest (verdict_store.guest_roots): a planted core there is never run
        tmp = self.state / "tmp"
        tmp.mkdir(parents=True)
        ran = self.tmp / "planted-ran"
        planted = tmp / f"frostline-lab-core.{os.getpid()}"
        planted.write_text(f'#!/usr/bin/env bash\ntouch "{ran}"\n')
        planted.chmod(0o755)
        self.ship()
        ran_at = self.tmp / "ran-at"
        done = self.run_it(RAN_AT=str(ran_at))
        self.assertEqual(done.returncode, 0, done.stderr)
        where = Path(ran_at.read_text())
        self.assertEqual(where.parent.parent, self.private)
        self.assertTrue(where.parent.name.startswith("frostline-lab-down."))
        self.assertFalse(ran.exists())
        self.assertEqual(
            list(tmp.iterdir()), [planted]
        )  # left alone, as it is not this script's

    def test_without_xdg_runtime_dir_the_copy_goes_in_a_private_cache(self) -> None:
        self.ship()
        ran_at = self.tmp / "ran-at"
        done = self.run_it(RAN_AT=str(ran_at), XDG_RUNTIME_DIR="")
        self.assertEqual(done.returncode, 0, done.stderr)
        cache = self.tmp / "home/.cache"
        self.assertEqual(Path(ran_at.read_text()).parent.parent, cache)
        self.assertEqual(cache.stat().st_mode & 0o777, 0o700)
        self.assertEqual(list(cache.iterdir()), [])

    def test_no_private_folder_at_all_is_a_failed_stop_said_in_one_object(
        self,
    ) -> None:
        environ = self.environ(XDG_RUNTIME_DIR="")
        del environ["HOME"]
        done = subprocess.run(
            ["bash", str(self.tree / "stack/tools/lab_down.sh")],
            env=environ,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(done.returncode, 1)
        self.assertEqual(json.loads(done.stdout)["error"], "internal")
        self.assertFalse(self.args.exists())

    def test_a_private_folder_that_is_a_link_is_a_failed_stop(self) -> None:
        link = self.tmp / "xdg-link"
        link.symlink_to(self.private)
        done = self.run_it(XDG_RUNTIME_DIR=str(link))
        self.assertEqual(done.returncode, 1)
        self.assertEqual(json.loads(done.stdout)["error"], "internal")
        self.assertFalse(self.args.exists())

    def test_a_core_that_cannot_run_is_a_failed_stop_said_in_one_object(self) -> None:
        self.ship("#!/nonexistent/interpreter\n")
        done = self.run_it()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(
            json.loads(done.stdout)["message"],
            "the lab tree's frostline-core did not run",
        )
        self.assertEqual(list(self.private.iterdir()), [])

    def test_a_private_folder_it_cannot_use_is_a_failed_stop_said_in_one_object(
        self,
    ) -> None:
        not_a_folder = self.tmp / "not-a-folder"
        not_a_folder.write_text("a file, not a folder")
        done = self.run_it(XDG_RUNTIME_DIR=str(not_a_folder))
        self.assertEqual(done.returncode, 1)
        self.assertEqual(json.loads(done.stdout)["error"], "internal")

    def core(self, body: str) -> None:
        self.ship("#!/usr/bin/env bash\n" + body)

    def test_a_killed_calls_leftover_build_is_removed_and_no_live_ones(self) -> None:
        ended = subprocess.Popen(["true"])
        ended.wait()
        for name in (
            f"frostline-lab-down.{ended.pid}.abc123",
            f"frostline-lab-down.{os.getpid()}.abc123",
            "frostline-lab-down.x.abc123",
        ):
            (self.private / name).mkdir()
            (self.private / name / "frostline-core").write_text("")
        (self.private / f"frostline-lab-down.{ended.pid}.file").write_text(
            ""
        )  # not a folder: not ours
        self.ship()
        done = self.run_it()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            sorted(p.name for p in self.private.iterdir()),
            sorted(
                [
                    f"frostline-lab-down.{ended.pid}.file",
                    f"frostline-lab-down.{os.getpid()}.abc123",
                    "frostline-lab-down.x.abc123",
                ]
            ),
        )

    def test_a_signal_to_the_script_alone_lets_the_stop_answer_once(self) -> None:
        started = self.tmp / "started"
        self.core(f'touch "{started}"; sleep 1; echo \'{{"ok":true}}\'\n')
        with subprocess.Popen(
            ["bash", str(self.tree / "stack/tools/lab_down.sh")],
            env=self.environ(),
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            text=True,
        ) as proc:
            for _ in range(200):
                if started.exists():
                    break
                time.sleep(0.05)
            proc.send_signal(signal.SIGTERM)  # the script's own pid, never the stop's
            out, _ = proc.communicate(timeout=30)
        self.assertEqual((proc.returncode, out), (0, '{"ok":true}\n'))
        self.assertEqual(list(self.private.iterdir()), [])

    def test_a_stop_killed_before_it_answered_is_said_in_one_object(self) -> None:
        self.core("kill -TERM $$\n")
        done = self.run_it()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(len(done.stdout.splitlines()), 1)
        self.assertEqual(json.loads(done.stdout)["message"], "the stop was interrupted")
        self.assertEqual(list(self.private.iterdir()), [])


# a stand-in for go/cmd/frostline-core/build.sh: it writes a binary, and can change the tree's go/ or fail on request
FAKE_BUILD = """#!/usr/bin/env bash
[ -z "${FAIL_BUILD:-}" ] || exit 1
[ -z "${TOUCH_GO:-}" ] || echo changed >> "$(dirname "$0")/main.go"
[ -z "${GOWORK_AT:-}" ] || printf '%s' "${GOWORK-unset}" > "$GOWORK_AT"
printf '#!/usr/bin/env bash\\necho built\\n' > "$1"
"""


class LabCoreTests(unittest.TestCase):
    """lab_core.sh: the prebuilt core and its stamp, built where Go is and checked wherever the tree goes."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.tree = self.tmp / "tree"
        build = self.tree / "go/cmd/frostline-core/build.sh"
        build.parent.mkdir(parents=True)
        build.write_text(FAKE_BUILD)
        (build.parent / "main.go").write_text("package main\n")

    def lab_core(self, verb: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(LAB_CORE), verb, str(self.tree)], env={**os.environ, **env},
            capture_output=True, text=True, timeout=60, check=False, stdin=subprocess.DEVNULL,
        )  # fmt: skip

    def test_a_build_writes_the_core_and_a_stamp_that_checks(self) -> None:
        done = self.lab_core("build")
        self.assertEqual(done.returncode, 0, done.stderr)
        core = self.tree / "lab-core/frostline-core"
        source = self.lab_core("source").stdout.strip()
        binary = hashlib.sha256(core.read_bytes()).hexdigest()
        self.assertEqual(
            (self.tree / "lab-core/frostline-core.stamp").read_text(),
            f"source {source}\nbinary {binary}\n",
        )
        self.assertEqual(core.stat().st_mode & 0o777, 0o755)
        self.assertEqual(
            sorted(p.name for p in core.parent.iterdir()),
            ["frostline-core", "frostline-core.stamp"],
        )
        self.assertEqual(self.lab_core("check").returncode, 0)

    def test_the_check_fails_once_the_trees_go_sources_change(self) -> None:
        self.assertEqual(self.lab_core("build").returncode, 0)
        (self.tree / "go/new.go").write_text("package main\n")
        done = self.lab_core("check")
        self.assertEqual(done.returncode, 1)
        self.assertIn("go sources changed since the build", done.stderr)

    def test_the_check_fails_for_another_binary(self) -> None:
        self.assertEqual(self.lab_core("build").returncode, 0)
        (self.tree / "lab-core/frostline-core").write_text("another\n")
        done = self.lab_core("check")
        self.assertEqual(done.returncode, 1)
        self.assertIn("not the one the stamp names", done.stderr)

    def test_a_build_whose_sources_changed_meanwhile_ships_nothing(self) -> None:
        done = self.lab_core("build", TOUCH_GO="1")
        self.assertEqual(done.returncode, 1)
        self.assertIn("changed during the build", done.stderr)
        self.assertEqual(list((self.tree / "lab-core").iterdir()), [])

    def test_a_failed_build_keeps_the_last_core_and_stamp(self) -> None:
        self.assertEqual(self.lab_core("build").returncode, 0)
        before = {p.name: p.read_bytes() for p in (self.tree / "lab-core").iterdir()}
        self.assertEqual(self.lab_core("build", FAIL_BUILD="1").returncode, 1)
        self.assertEqual(
            {p.name: p.read_bytes() for p in (self.tree / "lab-core").iterdir()}, before
        )

    def test_a_testdata_link_counts_by_its_target(self) -> None:
        # Go never reads a testdata folder, and the repository's autopsy cases hold dangling links there on purpose
        data = self.tree / "go/cmd/frostline-core/testdata"
        data.mkdir()
        (data / "leak").symlink_to("/nonexistent/one")
        first = self.lab_core("source")
        self.assertEqual(first.returncode, 0, first.stderr)
        (data / "leak").unlink()
        (data / "leak").symlink_to("/nonexistent/two")
        self.assertNotEqual(self.lab_core("source").stdout, first.stdout)

    def test_a_testdata_link_that_resolves_is_refused(self) -> None:
        # Go reads a testdata path when a file imports or embeds it (security read D1): `import _ "m/x/testdata/evil"` with
        # x/testdata/evil linked to a folder outside the tree builds the outside bytes, which the digest cannot see
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "evil.go").write_text(
            'package evil\n\nfunc init() { println("planted") }\n'
        )
        data = self.tree / "go/x/testdata"
        data.mkdir(parents=True)
        (data / "evil").symlink_to(outside)
        (self.tree / "go/cmd/frostline-core/main.go").write_text(
            'package main\n\nimport _ "m/x/testdata/evil"\n'
        )
        done = self.lab_core("source")
        self.assertEqual(done.returncode, 1)
        self.assertIn("testdata link that resolves", done.stderr)
        self.assertEqual(done.stdout, "")

    def test_a_testdata_link_to_a_large_folder_is_refused_without_walking_it(
        self,
    ) -> None:
        # nothing behind a link is ever walked or read: a link to / is refused at once
        data = self.tree / "go/testdata"
        data.mkdir()
        (data / "root").symlink_to("/")
        started = time.monotonic()
        done = self.lab_core("source")
        self.assertEqual(done.returncode, 1)
        self.assertIn("testdata link that resolves", done.stderr)
        self.assertLess(time.monotonic() - started, 10)

    def test_the_build_reads_no_workspace(self) -> None:
        # a go.work above the tree would swap modules for the build (D3): the build runs with GOWORK=off
        seen = self.tmp / "gowork"
        self.assertEqual(
            self.lab_core(
                "build", GOWORK_AT=str(seen), GOWORK="/elsewhere/go.work"
            ).returncode,
            0,
        )
        self.assertEqual(seen.read_text(), "off")
        build = (
            TOOLS.parents[1] / "go/cmd/frostline-core/build.sh"
        ).read_text()  # and the core's own build, wherever it runs
        self.assertIn(
            " GOWORK=off",
            next(x for x in build.splitlines() if x.startswith("export GOTOOLCHAIN=")),
        )

    def test_a_fifo_under_go_is_refused(self) -> None:
        os.mkfifo(self.tree / "go/pipe")
        done = self.lab_core("source")
        self.assertEqual(done.returncode, 1)
        self.assertIn("not a file, folder or link", done.stderr)

    def test_a_build_into_a_linked_lab_core_folder_is_refused(self) -> None:
        real = self.tmp / "elsewhere"
        real.mkdir()
        (self.tree / "lab-core").symlink_to(real)
        done = self.lab_core("build")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(list(real.iterdir()), [])

    def test_the_source_digest_follows_names_and_bytes_not_times(self) -> None:
        first = self.lab_core("source").stdout.strip()
        main = self.tree / "go/cmd/frostline-core/main.go"
        os.utime(main, (1, 1))
        self.assertEqual(self.lab_core("source").stdout.strip(), first)
        main.rename(main.with_name("other.go"))
        self.assertNotEqual(self.lab_core("source").stdout.strip(), first)


if __name__ == "__main__":
    unittest.main()
