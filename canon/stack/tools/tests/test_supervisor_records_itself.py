"""An `up` client killed between starting its supervisor and recording it left a session without `supervisor_pid` (lab 7,
12-03): after 600 s no judge counted it, while its supervisor ran on and held the device."""

import subprocess
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]


class SupervisorRecordsItself(unittest.TestCase):
    def test_the_supervisor_writes_its_own_pid_before_the_runner_starts(self) -> None:
        source = (TOOLS / "frostline_core.py").read_text()
        body = source[
            source.index("def cmd_supervise(") : source.index("def supervise_tail(")
        ]
        self.assertLess(
            body.index("supervisor_pid=os.getpid()"),
            body.index("update(runsh_pid=proc.pid)"),
        )

    def test_the_run_is_told_who_supervises_it(self) -> None:
        """the run's monitor ends the run when this process is killed (monitor.supervisor_gone): told before the run starts"""
        source = (TOOLS / "frostline_core.py").read_text()
        body = source[
            source.index("def cmd_supervise(") : source.index("def supervise_tail(")
        ]
        self.assertLess(
            body.index("env['FROSTLINE_SUPERVISOR'] = '%d %d' % (os.getpid(), "),
            body.index("FUN.in_helper_scope(unit, 'run', run_argv)"),
        )

    def test_the_supervisor_tells_run_sh_the_processors(self) -> None:
        """what run.sh would start a Python for: the same words from the same function"""
        source = (TOOLS / "frostline_core.py").read_text()
        body = source[
            source.index("def cmd_supervise(") : source.index("def supervise_tail(")
        ]
        asked = "FC.app_cpus(set((s['variant'] or '').split('+')))"
        self.assertIn("FROSTLINE_APP_CPUS=" + asked, body)
        sys.path.insert(0, str(TOOLS))
        self.addCleanup(sys.path.remove, str(TOOLS))
        import frostline_config

        for variant in ("", "skia+cpuall", None):
            said = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(TOOLS / "frostline_config.py"),
                    "--app-cpus",
                    variant or "",
                ],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            told = eval(asked, {"FC": frostline_config, "s": {"variant": variant}})
            self.assertEqual(told, said)


if __name__ == "__main__":
    unittest.main()
