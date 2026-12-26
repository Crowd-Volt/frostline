"""first-run-metal 12-14 (founder: nothing in the background that leaves a first run broken without an alert): install.sh installs
the Metal packages (lavapipe, libLLVM 19, the pinned LLVM 19 shader compiler) and the video encoder / C compiler, one visible timed
step each. 12-16 (onboarding-2): they start once setup has published the runtime, beside its first launch, and the install waits
for them and prints each step before the Self-test. A failure says what is off and the exact fix. The FROSTLINE_NO_* switches skip
a step. No package job is detached or left running. Runs the installer's own functions with apt-get, apt-cache and dpkg shims;
nothing is installed."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "kit/install.sh"


def block() -> str:
    t = INSTALL.read_text()
    a = t.index("METAL_PKGS=(")
    m = re.compile(r"^pkg_steps_join\(\) \{.*?^\}\n", re.S | re.M).search(t, a)
    assert m, "pkg_steps_join not found after METAL_PKGS"
    return t[a : m.end()]


class MetalStep(unittest.TestCase):
    def run_steps(
        self,
        env: dict[str, str] | None = None,
        apt_fail: str = "",
        phase: str = "apply",
        installed: str = "",
        run: str = "pkg_steps",
        store: str = "/nonexistent/store",
        apt_mark: str = "/dev/null",
    ) -> tuple[str, list[str], str]:
        """Run pkg_steps with shims. apt_fail: a word; an apt-get install whose arguments contain it fails.
        installed: the packages dpkg -s says are already there. Returns (stdout, the apt calls, the log)."""
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            bin_ = d / "bin"
            bin_.mkdir()
            calls = d / "calls"
            (bin_ / "apt-get").write_text(
                '#!/bin/sh\necho "apt-get $*" >> {}\n: > {}\ncase "$*" in *install*{}*) [ -n "{}" ] && exit 100;; esac\nexit 0\n'.format(
                    calls, apt_mark, apt_fail or "NEVER", apt_fail
                )
            )
            (bin_ / "apt-cache").write_text(
                f'#!/bin/sh\necho "apt-cache $*" >> {calls}\nexit 0\n'
            )
            (bin_ / "dpkg").write_text(
                f'#!/bin/sh\ncase " {installed} " in *" $2 "*) exit 0;; esac\nexit 1\n'
            )
            for f in bin_.iterdir():
                f.chmod(0o755)
            log = d / "install.log"
            work = d / "work"
            work.mkdir()
            script = (
                f"set -u\nPHASE={phase}; LOG={log}; G=; N=; D=; R=; Y=; OKM=ok; WORK={work}; PKG_PID=; PKG_MARK={d}/mark\n"
                'exec {LOGFD}>>"$LOG"\nlog() { printf "%s\\n" "$*" >> "$LOG"; }\nwarn() { echo "WARN $1: $2"; }\n'
                'would() { echo "WOULD $1: $2"; }\ntick_start() { :; }\ntick_stop() { :; }\n'
                # the installer's fallback too: a machine with Frostline has a store there, and the steps then start beside the setup
                f"{block().replace('/etc/frostline/store', store).replace('/var/lib/frostline-store', f'{d}/no-store')}\n{run}\n"
            )
            r = subprocess.run(
                ["bash", "-c", script],
                capture_output=True,
                text=True,
                timeout=60,
                env=dict(
                    os.environ,
                    PATH="{}:{}".format(bin_, os.environ["PATH"]),
                    **(env or {}),
                ),
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            return (
                r.stdout,
                (calls.read_text().splitlines() if calls.exists() else []),
                (log.read_text() if log.exists() else ""),
            )

    def test_foreground_steps_say_what_and_why_then_finish(self) -> None:
        out, calls, log = self.run_steps()
        installs = [c for c in calls if " install " in c]
        self.assertEqual(
            len(installs), 2, calls
        )  # one step each, in order, waited for (the shim returns before the next starts)
        self.assertIn(
            "libllvm19=1:19.1.1-1ubuntu1~24.04.2 libdrm2 clang-19=1:19.1.1-1ubuntu1~24.04.2",
            installs[0],
        )
        self.assertIn(" libdrm2 ", installs[0])
        self.assertNotIn(
            "mesa-vulkan-drivers", installs[0]
        )  # the kit carries its own lavapipe (LLVM 19)
        self.assertTrue(installs[1].endswith("ffmpeg build-essential"), installs[1])
        lines = out.splitlines()
        self.assertIn("Metal (GPU-drawn apps)", lines[0])
        self.assertIn(
            "installing libllvm19 libdrm2 clang-19 llvm-19 llvm-19-dev (about",
            lines[0],
        )
        self.assertIn(
            "without it frostline up refuses apps that draw with Metal", lines[0]
        )
        self.assertRegex(lines[1], r"ok Metal \(GPU-drawn apps\)\s+\d+s$")
        self.assertIn("Video encoder, C compiler", lines[2])
        self.assertRegex(lines[3], r"ok Video encoder, C compiler\s+\d+s$")
        self.assertIn("RUN Metal (GPU-drawn apps): apt-get install", log)

    def test_pin_gone_installs_the_current_build(self) -> None:
        out, calls, _ = self.run_steps(apt_fail="=1:19")
        installs = [c for c in calls if " install " in c]
        self.assertIn("=1:19", installs[0])
        self.assertIn("apt-get update -qq", calls)
        self.assertTrue(
            installs[1].endswith("libllvm19 libdrm2 clang-19 llvm-19 llvm-19-dev"),
            installs[1],
        )
        self.assertNotIn("WARN", out)

    def test_failure_says_what_is_off_and_the_fix(self) -> None:
        out, _, _ = self.run_steps(apt_fail="libdrm2")
        warn = [line for line in out.splitlines() if line.startswith("WARN Metal")]
        self.assertEqual(len(warn), 1, out)
        self.assertIn("NOT installed", warn[0])
        self.assertIn(
            "until it is, frostline up refuses apps that draw with Metal", warn[0]
        )
        self.assertIn(
            "Fix: sudo apt-get update && sudo apt-get install -y libllvm19 libdrm2 clang-19 llvm-19 llvm-19-dev",
            warn[0],
        )
        self.assertRegex(out, r"ok Video encoder, C compiler")  # the install goes on

    def test_opt_outs_and_installed_packages_skip(self) -> None:
        out, calls, _ = self.run_steps(
            env={"FROSTLINE_NO_METAL_LIBS": "1", "FROSTLINE_NO_FFMPEG": "1"},
            installed="build-essential",
        )
        installs = [c for c in calls if " install " in c]
        self.assertEqual(len(installs), 1, calls)
        self.assertNotIn("libdrm2", installs[0])
        self.assertIn("clang-19=", installs[0])
        self.assertNotIn("Video encoder", out)
        out, calls, _ = self.run_steps(
            env={
                "FROSTLINE_NO_SHADER_COMPILER": "1",
                "FROSTLINE_NO_METAL_LIBS": "1",
                "FROSTLINE_NO_FFMPEG": "1",
                "FROSTLINE_NO_BUILD_ESSENTIAL": "1",
            }
        )
        self.assertEqual((out, calls), ("", []))

    def test_plan_only_says_what_it_would_do(self) -> None:
        out, calls, _ = self.run_steps(phase="plan")
        self.assertEqual(calls, [])
        self.assertIn(
            "WOULD Metal (GPU-drawn apps): beside setup's first launch, waited for", out
        )

    def test_beside_setup_starts_once_the_runtime_is_published_and_is_waited_for(
        self,
    ) -> None:
        """the steps wait for <key>.setup.json in the store, then run; the join prints their lines, each said to be beside setup"""
        with tempfile.TemporaryDirectory() as store:
            rt = Path(store, "cache/runtimes")
            rt.mkdir(parents=True)
            Path(store, "where").write_text(store + "\n")
            published = rt / "ios-26.5-23F77-arm64.setup.json"
            # setup goes on until the steps have started: one that ends in the same moment has them in the foreground, as the next test
            started = 'until [ -e "$WORK/pkgsteps.ran" ]; do sleep 0.05; done'
            run = f"pkg_steps_beside\nsleep 2\n[ -e {store}/apt-ran ] && echo EARLY\n: > {published}\n{started}\npkg_steps_join\n"
            out, calls, _ = self.run_steps(
                run=run, store=f"{store}/where", apt_mark=f"{store}/apt-ran"
            )
        installs = [c for c in calls if " install " in c]
        self.assertEqual(len(installs), 2, (out, calls))
        self.assertNotIn(
            "EARLY", out
        )  # nothing installed before the runtime was published
        self.assertIn("(about 30 s, beside setup)", out)
        self.assertRegex(out, r"ok Video encoder, C compiler\s+\d+s")

    def test_setup_that_ends_before_the_runtime_installs_nothing_beside_it(
        self,
    ) -> None:
        """no runtime published and setup over: the waiter ends without apt; the join then runs the steps in the foreground"""
        out, calls, _ = self.run_steps(run="pkg_steps_beside\npkg_steps_join\n")
        installs = [c for c in calls if " install " in c]
        self.assertEqual(len(installs), 2, (out, calls))
        self.assertNotIn("beside setup)", out)


class NothingDetached(unittest.TestCase):
    def test_no_detached_package_job(self) -> None:
        t = INSTALL.read_text()
        self.assertNotIn("setsid nohup", t)
        self.assertNotIn("optional_after_install", t)
        self.assertNotIn("METAL_PID", t)

    def test_steps_start_beside_setup_and_are_joined_before_the_self_test(self) -> None:
        t = INSTALL.read_text()
        start = t.index("  pkg_steps_beside\n  if ! setup_ok; then")
        failed = t.index(
            'wait "$PKG_STEPS_PID"; }', start
        )  # a setup that fails waits for them too
        join = t.index("  pkg_steps_join   # first-run-metal")
        selftest = t.index('doit_soft "Self-test"')
        self.assertLess(start, failed)
        self.assertLess(failed, join)
        self.assertLess(join, selftest)
        self.assertIn(
            '[ "$RUN_SETUP" = 1 ] && [ "$PHASE" = apply ] || pkg_steps', t
        )  # --no-setup and the plan run them too


if __name__ == "__main__":
    unittest.main()
