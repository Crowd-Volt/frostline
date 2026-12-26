"""The resident worker's own Go tests (resident-worker/*_test.go), under the race detector.

resident-worker is a Go module of its own beside canon/go, so the Go gate's `go test -race ./...` (canon/go/tools/check.py)
never reaches it. This runs them in every check; pr_check puts its pinned Go on PATH (canon/ci/test_tools.py).
"""

import os
import pwd
import subprocess
import unittest
from pathlib import Path

WORKER_SRC = Path(__file__).resolve().parents[1] / "resident-worker"
# pr_check gives each job its own HOME: without this the race-built standard library is rebuilt in every check. The account's
# own Go build cache is the one the Go gate fills (and canon/ci/pool_janitor.py trims).
GOCACHE = os.environ.get("GOCACHE") or str(
    Path(pwd.getpwuid(os.getuid()).pw_dir) / ".cache/go-build"
)


class ResidentWorkerGoTests(unittest.TestCase):
    def test_the_modules_go_tests_pass_under_the_race_detector(self) -> None:
        env = dict(
            os.environ,
            GOTOOLCHAIN="local",
            GOFLAGS="-mod=mod -trimpath",  # one build for all checkouts (check.py go_env)
            GOPROXY="off",
            CGO_ENABLED="1",
            GOCACHE=GOCACHE,
        )
        p = subprocess.run(
            ["go", "test", "-race", "-count=1", "./..."],
            cwd=WORKER_SRC,
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
        )
        self.assertEqual(p.returncode, 0, (p.stdout + p.stderr)[-4000:])
        self.assertIn("ok  \tfrostline-resident", p.stdout)


if __name__ == "__main__":
    unittest.main()
