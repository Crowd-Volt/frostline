"""`frostline record analyze` for the tests of its Python callers (record --element's region summary, the parity board): the Go
analyzer's own route, built from canon/go/cli/recordanalyze/testdata/front once per test process with the local Go toolchain."""

import atexit
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

GO = Path(__file__).resolve().parents[3] / "go"
_BUILT: dict[str, Path | None] = {}


def front() -> Path | None:
    """the built analyzer (an executable taking `record analyze PATH ... --json`), None without a Go toolchain"""
    if "path" in _BUILT:
        return _BUILT["path"]
    _BUILT["path"] = None
    if shutil.which("go") is None:
        return None
    folder = Path(tempfile.mkdtemp(prefix="fl-analyze-front-"))
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    out = folder / "front"
    env = dict(
        os.environ,
        GOTOOLCHAIN="local",
        CGO_ENABLED="0",
        GOFLAGS="-mod=mod",
        GOPROXY="off",
        GOTELEMETRY="off",
        GOCACHE=str(folder / "cache"),  # nothing left in the test's HOME
        XDG_CONFIG_HOME=str(folder / "config"),
    )
    built = subprocess.run(
        [
            "go",
            "build",
            "-trimpath",
            "-buildvcs=false",
            "-o",
            str(out),
            "./cli/recordanalyze/testdata/front",
        ],
        cwd=GO,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if built.returncode:
        raise AssertionError("go build failed: " + built.stderr[-2000:])
    shutil.rmtree(folder / "cache", ignore_errors=True)
    _BUILT["path"] = out
    return out
