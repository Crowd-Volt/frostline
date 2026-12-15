"""first-run-metal 12-14 (founder: nothing in the background that leaves a first run broken without an alert): install.sh installs
the Metal packages (lavapipe, libLLVM 19, the pinned LLVM 19 shader compiler) and the video encoder / C compiler in the foreground
after setup, one visible timed step each, and waits for them. A failure says what is off and the exact fix. The FROSTLINE_NO_*
switches skip a step. No package job is detached or left running in the background. Runs the installer's own functions with
apt-get, apt-cache and dpkg shims; nothing is installed."""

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
    m = re.compile(r"^pkg_step\(\) \{.*?^\}\n", re.S | re.M).search(t, a)
    assert m, "pkg_step not found after METAL_PKGS"
    return t[a : m.end()]


class MetalStep(unittest.TestCase):
    def run_steps(
        self,
        env: dict[str, str] | None = None,
        apt_fail: str = "",
        phase: str = "apply",
        installed: str = "",
    ) -> tuple[str, list[str], str]:
        """Run pkg_steps with shims. apt_fail: a word; an apt-get install whose arguments contain it fails.
        installed: the packages dpkg -s says are already there. Returns (stdout, the apt calls, the log)."""
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            bin_ = d / "bin"
            bin_.mkdir()
            calls = d / "calls"
            (bin_ / "apt-get").write_text(
                '#!/bin/sh\necho "apt-get $*" >> {}\ncase "$*" in *install*{}*) [ -n "{}" ] && exit 100;; esac\nexit 0\n'.format(
                    calls, apt_fail or "NEVER", apt_fail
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
            script = (
                f'set -u\nPHASE={phase}; LOG={log}; G=; N=; D=; R=; Y=; OKM=ok\nexec {{LOGFD}}>>"$LOG"\n'
                'log() { printf "%s\\n" "$*" >> "$LOG"; }\nwarn() { echo "WARN $1: $2"; }\nwould() { echo "WOULD $1: $2"; }\n'
                f"{block()}\npkg_steps\n"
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
            "libllvm19=1:19.1.1-1ubuntu1~24.04.2 clang-19=1:19.1.1-1ubuntu1~24.04.2",
            installs[0],
        )
        self.assertIn("mesa-vulkan-drivers ", installs[0])
        self.assertTrue(installs[1].endswith("ffmpeg build-essential"), installs[1])
        lines = out.splitlines()
        self.assertIn("Metal (GPU-drawn apps)", lines[0])
        self.assertIn(
            "installing mesa-vulkan-drivers libllvm19 clang-19 llvm-19 llvm-19-dev (about",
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
            installs[1].endswith(
                "mesa-vulkan-drivers libllvm19 clang-19 llvm-19 llvm-19-dev"
            ),
            installs[1],
        )
        self.assertNotIn("WARN", out)

    def test_failure_says_what_is_off_and_the_fix(self) -> None:
        out, _, _ = self.run_steps(apt_fail="mesa-vulkan-drivers")
        warn = [line for line in out.splitlines() if line.startswith("WARN Metal")]
        self.assertEqual(len(warn), 1, out)
        self.assertIn("NOT installed", warn[0])
        self.assertIn(
            "until it is, frostline up refuses apps that draw with Metal", warn[0]
        )
        self.assertIn(
            "Fix: sudo apt-get update && sudo apt-get install -y mesa-vulkan-drivers libllvm19 clang-19 llvm-19 llvm-19-dev",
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
        self.assertNotIn("mesa-vulkan-drivers", installs[0])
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
            "WOULD Metal (GPU-drawn apps): after setup, in the foreground", out
        )


class NothingDetached(unittest.TestCase):
    def test_no_background_package_job(self) -> None:
        t = INSTALL.read_text()
        self.assertNotIn("setsid nohup", t)
        self.assertNotIn("optional_after_install", t)
        self.assertNotIn("METAL_PID", t)

    def test_steps_run_after_setup_and_before_the_self_test(self) -> None:
        t = INSTALL.read_text()
        setup = t.index("if ! setup_ok; then")
        step = t.index("  pkg_steps   # first-run-metal")
        selftest = t.index('doit_soft "Self-test"')
        self.assertLess(setup, step)
        self.assertLess(step, selftest)
        self.assertIn(
            '[ "$RUN_SETUP" = 1 ] && [ "$PHASE" = apply ] || pkg_steps', t
        )  # --no-setup and the plan run them too


if __name__ == "__main__":
    unittest.main()
