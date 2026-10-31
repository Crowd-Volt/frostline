"""Pure verdict for the directly supervised, intentionally fatal fixture.

Call only with the actual direct mldr Popen return code and retained stdout.
The native owner authenticates the core, runtime, fixture, CPU, limits and
process identity using the existing executor. This file launches nothing.
"""
import re
import signal


def verify(*, nonce, returncode, stdout, timed_out=False):
    if not isinstance(nonce, str) or re.fullmatch(r"[0-9a-f]{16}", nonce) is None:
        raise ValueError("invalid fixture nonce")
    if not isinstance(stdout, str):
        raise TypeError("stdout must be the retained decoded output")
    begin = f"blocked-fault-direct nonce={nonce} begin"
    armed = f"blocked-fault-direct nonce={nonce} armed-handler=1 blocked=1 address=16"
    lines = stdout.splitlines()
    checks = {
        "not_timed_out": timed_out is False,
        "kernel_sigsegv": type(returncode) is int and returncode == -signal.SIGSEGV,
        "one_begin": lines.count(begin) == 1,
        "one_armed": lines.count(armed) == 1,
        "marker_order": begin in lines and armed in lines and lines.index(begin) < lines.index(armed),
        "handler_absent": "blocked-fault-direct handler-ran" not in stdout,
        "survived_absent": "blocked-fault-direct survived" not in stdout,
        "only_own_markers": all(
            line in (begin, armed) for line in lines
            if line.startswith("blocked-fault-direct")
        ),
    }
    return {
        "kind": "direct-blocked-genuine-fault-negative-control",
        "passed": all(checks.values()),
        "checks": checks,
        "raw_returncode": returncode,
        "expected_signal": int(signal.SIGSEGV),
        "scope": "A genuine blocked synchronous fault kills the directly launched fixture without its handler running.",
        "ui_passed": False,
        "app_qualified": False,
        "fork_spawn_qualified": False,
        "mode_off_qualified": False,
    }
