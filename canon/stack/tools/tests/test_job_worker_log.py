"""A job the core starts (pyruntime Detach, ports.RuntimeJobs) may start the shared-cache worker. The core marks the job as one of
its processes, so the job's own open files are the files no worker it starts may hold (frostline_guard.worker_problem). Detach
wrote a job's output to bgcache.log, the worker's own log (frostline_core._cache_spawn): every worker a job started was refused,
"fd 1 is one of the step's own files" (lab 5, 12-15: 354 refusals, mostly after `down`'s order-record kick), and a cache-ready
wait's build never started. The two log names are read from the code that opens them.

Run: cd canon/stack/tools/tests && python3 -m unittest test_job_worker_log"""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
RUNNER = TOOLS.parents[1] / "go/adapters/pyruntime/runner.go"

JOB = """
import os, subprocess, sys
sys.path.insert(0, sys.argv[1])
import frostline_guard as G
G.enter_process()
worker = 'import sys; sys.path.insert(0, sys.argv[1]); import frostline_guard as G; G.enter_process(); print("worker ran")'
with open(sys.argv[2], 'ab') as log:
    p = subprocess.Popen([sys.executable, '-c', worker, sys.argv[1]], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                         start_new_session=True, close_fds=True, env=G.worker_env('cache-build', os.environ))
sys.exit(p.wait())
"""


def job_log() -> str:
    """the file Detach appends a job's output to"""
    (name,) = re.findall(
        r'^const (?:JobLog|BackgroundLog) = "([^"/]+)"$', RUNNER.read_text(), re.M
    )
    return name


def worker_log() -> str:
    """the file _cache_spawn gives the shared-cache worker"""
    src = (TOOLS / "frostline_core.py").read_text()
    body = src[src.index("def _cache_spawn(") :]
    body = body[: body.index("\ndef ")]
    (name,) = set(re.findall(r"open\(AGENT_ROOT / '([^'/]+)', 'ab'\)", body))
    return name


class JobStartsTheCacheWorker(unittest.TestCase):
    def test_a_job_started_by_the_core_starts_the_cache_worker(self) -> None:
        with tempfile.TemporaryDirectory() as agent:
            job_out = Path(agent, job_log())
            worker_out = Path(agent, worker_log())
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin"),
                "FROSTLINE_CORE_NONDUMPABLE": "1",
            }
            with job_out.open("ab") as out:
                rc = subprocess.run(
                    [sys.executable, "-c", JOB, str(TOOLS), str(worker_out)],
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=out,
                    env=env,
                    timeout=60,
                    check=False,
                ).returncode
            said = worker_out.read_text() + job_out.read_text()
            self.assertNotIn("refused", said)
            self.assertIn("worker ran", worker_out.read_text())
            self.assertEqual(rc, 0, said)


if __name__ == "__main__":
    unittest.main()
