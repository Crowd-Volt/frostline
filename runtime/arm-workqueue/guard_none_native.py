#!/usr/bin/env python3
"""Run owned Linux guard tests against the exact native production functions."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import resource
import secrets
import signal
import subprocess
import time

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("workspace", HERE.parent / "arm-cpu-query/workspace.py")
workspace = importlib.util.module_from_spec(spec)
spec.loader.exec_module(workspace)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--production-source", type=Path, required=True)
    parser.add_argument("--production-sha256", required=True)
    args = parser.parse_args()
    assert platform.system() == "Linux" and platform.machine() == "aarch64"
    assert sha(args.production_source) == args.production_sha256
    data = args.production_source.read_bytes()
    start = data.index(b"#if defined(__aarch64__) || defined(__arm64__)\n/* Public anonymous current-task MAX_NONE")
    end = data.index(b"\n#endif\n\nvoid elfcalls_make", start) + len(b"\n#endif")
    functions = data[start:end] + b"\n"
    run = workspace.output_root() / "arm-workqueue/diagnostics" / (
        "guard-none-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(3))
    run.mkdir(parents=True, exist_ok=False)
    (run / "production-guard.h").write_bytes(functions)
    compiler = Path("/usr/bin/aarch64-linux-gnu-gcc-13")
    assert sha(compiler) == "a20520ee21543f243d40636a9181a142c45ecd989de31ab86b99a8ea5ada870d"
    record = {
        "kind": "owned-Linux-production-guard-tests", "passed": False,
        "Apple_execution": False, "app_qualified": False,
        "production_source": str(args.production_source),
        "production_sha256": args.production_sha256,
        "extracted_sha256": sha(run / "production-guard.h"),
        "driver_sha256": sha(HERE / "guard_none_native.c"),
        "runner_sha256": sha(__file__), "compiler_sha256": sha(compiler), "steps": [],
        "scope": "Exact native guard functions; Linux permission, lifetime, failure, fork and serialization controls. No Darwin ABI, runtime or app credit.",
    }
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        commands = [
            ("compile", [str(compiler), "-std=gnu11", "-O2", "-pthread", "-Wall", "-Wextra",
                         "-I", str(run), str(HERE / "guard_none_native.c"), "-o", str(run / "probe")]),
            ("execute", [str(run / "probe")]),
        ]
        for name, argv in commands:
            argv = ["taskset", "-c", "6,7", "prlimit", "--as=4294967296", "--", *argv]
            step = {"name": name, "argv": argv, "timeout": 45}
            record["steps"].append(step)
            start_time = time.monotonic()
            with (run / (name + ".stdout")).open("xb") as out, (run / (name + ".stderr")).open("xb") as err:
                child = subprocess.Popen(argv, stdout=out, stderr=err, start_new_session=True)
                try:
                    step["exit"] = child.wait(timeout=45)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    step["exit"] = child.wait()
                    step["timed_out"] = True
                finally:
                    # A failed fork-recovery control may leave its owned child
                    # behind after the driver dies; retire this process group.
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            step["seconds"] = time.monotonic() - start_time
            assert step["exit"] == 0, name + " failed; see retained logs"
        output = (run / "execute.stdout").read_text()
        expected = re.findall(r'check\("([^"\n]+)"', (HERE / "guard_none_native.c").read_text())
        actual = re.findall(r"^guard-native-check name=(\S+) passed=1$", output, re.MULTILINE)
        assert len(expected) == len(set(expected)) and sorted(actual) == sorted(expected)
        assert re.search(rf"^guard-native-complete checks={len(expected)} failed=0 Apple-execution=0$", output, re.MULTILINE)
        record["checks"] = actual
        record["probe_sha256"] = sha(run / "probe")
        assert sha(args.production_source) == args.production_sha256
        record["passed"] = True
    except Exception as error:
        record["error"] = repr(error)
    finally:
        (run / "receipt.json").write_text(json.dumps(record, indent=2) + "\n")
        print(json.dumps({"directory": str(run), "receipt_sha256": sha(run / "receipt.json"), **record}, indent=2))
    return 0 if record["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
