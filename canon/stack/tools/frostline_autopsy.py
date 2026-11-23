#!/usr/bin/env python3
"""frostline autopsy: fast, deterministic, agent-ready crash/hang/fault forensics bundle.

Reads a Frostline run directory (live device or archived run path) strictly read-only without
following symlinks outside the run directory, extracts a bounded structured JSON verdict:
  - death/fault verdict (signal/abort/timeout/OOM/limit-hit/exit code, faulting process & thread,
    symbolized stack frames from native faults, .ips/.crash, gdb/lldb traces, /proc maps, and
    shared-cache symbol maps)
  - last 50 runtime/system anomalies (Mach/XPC lookup misses 1102, unimplemented syscalls ENOSYS,
    frostline-limit-hit entries, authoritative cgroup counters and runner-reported daemon exits)
  - UI state at death (last captured AX/UI tree summary: focused element, visible alerts/sheets,
    top-level view hierarchy; plus paths and timestamps of the last 3 captured frames/retained JPEG)
  - actionable next hints (suspected layer: app, runtime, daemon, resource-limit, timeout) with
    exact file:line evidence citations

Python 3 stdlib only. Strictly bounded output size and mandatory secret redaction.
"""

from __future__ import annotations

import argparse
import bisect
import collections
import datetime
import io
import json
import math
import os
import re
import stat
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import frostline_report as _FR
except Exception:  # noqa: BLE001 - fallback when imported standalone
    _FR = None
try:
    import frostline_runs as _FRU
except Exception:  # noqa: BLE001 - fallback when imported standalone
    _FRU = None

Record = dict[str, Any]
JsonValue = None | bool | int | float | str | list[Any] | Record

SCHEMA_VERSION = 1
ANOMALY_CAP = 50
STACK_CAP = 32
TOP_VIEWS_CAP = 25
ALERTS_CAP = 10
FRAMES_CAP = 3
EVIDENCE_CAP = 12
REFUSED_SYMLINKS_CAP = 64
NOTES_CAP = 32
MAX_SCAN_FILES = 96
MAX_FILE_BYTES = 2 << 20  # 2 MiB full scan per text log
HEAD_SLICE_BYTES = 256 << 10  # head window when a file exceeds MAX_FILE_BYTES
TAIL_SLICE_BYTES = 1792 << 10  # tail window when a file exceeds MAX_FILE_BYTES
MAX_LOG_READ_BYTES = 4 << 20  # includes bytes read to preserve exact tail line numbers
MAX_LINE_BYTES = 8 << 10
MAX_JSON_DEPTH = 64
MAX_DISCOVERY_ENTRIES = 4096
ANALYSIS_SECONDS = 1.5
MAX_JSON_BYTES = 8 << 20  # max JSON/tree/IPS file read
MAX_MAPS_BYTES = 8 << 20  # max /proc maps or symbol-map file read
MAX_OUTPUT_BYTES = 128 << 10  # strict serialized JSON output ceiling (128 KiB)
EXCERPT_MAX = 240

SIGNALS = {
    1: "SIGHUP",
    2: "SIGINT",
    3: "SIGQUIT",
    4: "SIGILL",
    5: "SIGTRAP",
    6: "SIGABRT",
    7: "SIGBUS",
    8: "SIGFPE",
    9: "SIGKILL",
    10: "SIGUSR1",
    11: "SIGSEGV",
    12: "SIGUSR2",
    13: "SIGPIPE",
    14: "SIGALRM",
    15: "SIGTERM",
    17: "SIGCHLD",
    19: "SIGSTOP",
}
SIG_BY_NAME = {v: k for k, v in SIGNALS.items()}

# Common Darwin BSD syscall numbers for fast self-contained resolution (subset + common missing calls).
_BSD_SYSCALLS_FALLBACK = {
    1: "exit",
    2: "fork",
    3: "read",
    4: "write",
    5: "open",
    6: "close",
    7: "wait4",
    20: "getpid",
    26: "ptrace",
    37: "kill",
    46: "sigaction",
    54: "ioctl",
    59: "execve",
    73: "munmap",
    74: "mprotect",
    92: "fcntl",
    97: "socket",
    98: "connect",
    197: "mmap",
    202: "sysctl",
    244: "posix_spawn",
    274: "sysctlbyname",
    294: "shared_region_check_np",
    296: "vm_pressure_monitor",
    323: "process_policy",
    328: "__pthread_kill",
    336: "proc_info",
    360: "bsdthread_create",
    362: "kqueue",
    363: "kevent",
    368: "workq_kernreturn",
    373: "ledger",
    374: "kevent_qos",
    375: "kevent_id",
    438: "shared_region_map_and_slide_np",
    440: "memorystatus_control",
    446: "proc_rlimit_control",
    447: "connectx",
    451: "telemetry",
    452: "proc_uuid_policy",
    453: "memorystatus_get_level",
    458: "coalition",
    459: "coalition_info",
    460: "necp_match_policy",
    477: "proc_trace_log",
    483: "csrctl",
    490: "netagent_trigger",
    491: "stack_snapshot_with_config",
    494: "persona",
    496: "mach_eventlink_signal",
    499: "work_interval_ctl",
    500: "getentropy",
    501: "necp_open",
    502: "necp_client_action",
    515: "ulock_wait",
    516: "ulock_wake",
    520: "terminate_with_payload",
    521: "abort_with_payload",
    529: "os_fault_with_payload",
    530: "kqueue_workloop_ctl",
    533: "log_data",
    534: "memorystatus_available_memory",
    538: "task_inspect_for_pid",
    539: "task_read_for_pid",
    544: "ulock_wait2",
    545: "proc_info_extended_id",
}

OS_REASON_NS = {
    0: "INVALID",
    1: "JETSAM",
    2: "SIGNAL",
    3: "CODESIGNING",
    4: "HANGTRACER",
    5: "TEST",
    6: "DYLD",
    7: "LIBXPC",
    8: "OBJC",
    9: "EXEC",
    10: "SPRINGBOARD",
    11: "TCC",
    12: "REPORTCRASH",
    13: "COREANIMATION",
    14: "AGGREGATED",
    15: "RUNNINGBOARD",
    16: "SKYWALK",
    17: "SETTINGS",
    18: "LIBSYSTEM",
    19: "FOUNDATION",
    20: "WATCHDOG",
    21: "METAL",
}

KNOWN_SITES = {
    ("libxpc.dylib", 0x34F44): (
        "_xpc_connection_handle_disconnect_event.cold.1",
        "libxpc-invalid-recv-port",
    ),
    ("AttributeGraph", 0x2BD64): (
        "AG::precondition_failure",
        "attributegraph-precondition",
    ),
    ("libdispatch.dylib", 0x38ADC): (
        "_dispatch_root_queue_drain_deferred_wlh.cold.1",
        "libdispatch-invalid-wlh",
    ),
    ("libdispatch.dylib", 0x273E4): (
        "_dispatch_kevent_workloop_poke_drain+0x11c",
        "libdispatch-workloop-return-uaf",
    ),
}

SIG_BY_SYMBOL = (
    (
        re.compile(r"_dispatch_kevent_workloop_poke_drain"),
        "libdispatch-workloop-return-uaf",
    ),
    (
        re.compile(
            r"_xpc_connection_handle_disconnect_event|Disconnect with invalid receive port"
        ),
        "libxpc-invalid-recv-port",
    ),
    (
        re.compile(r"_dispatch_root_queue_drain_deferred_wlh|Invalid wlh state"),
        "libdispatch-invalid-wlh",
    ),
    (re.compile(r"precondition_failure|AttributeGraph"), "attributegraph-precondition"),
    (re.compile(r"__simple_abort|abort_with_payload"), "simple-abort"),
)

RUNTIME_IMAGES = frozenset(
    (
        "libsystem_kernel.dylib",
        "libsystem_c.dylib",
        "libsystem_pthread.dylib",
        "libsystem_platform.dylib",
        "libsystem_malloc.dylib",
        "libxpc.dylib",
        "libdispatch.dylib",
        "libdyld.dylib",
        "dyld_sim",
        "dyld",
        "mldr",
        "darlingserver",
        "DisplayHost",
        "AttributeGraph",
        "libobjc.A.dylib",
        "libc++abi.dylib",
        "libswiftCore.dylib",
        "CoreFoundation",
        "Foundation",
        "UIKitCore",
        "QuartzCore",
        "FrontBoardServices",
        "BackBoardServices",
        "BoardServices",
        "RunningBoardServices",
        "Security",
        "CFNetwork",
    )
)
DAEMON_PROCS = frozenset(
    (
        "darlingserver",
        "DisplayHost",
        "DisplayHost-stage",
        "notifyd",
        "securityd",
        "trustd",
        "cfprefsd",
        "lsd",
        "tccd",
        "runningboardd",
        "backboardd",
        "configd_sim",
        "mdnsd",
        "mDNSResponder",
        "containermanagerd",
        "kb-arbiter",
        "keybagd",
        "nsurlsessiond",
        "usernoted",
        "accountsd",
    )
)
SYSTEM_ALERT_TYPES = frozenset(
    (
        "alert",
        "sheet",
        "actionsheet",
        "dialog",
        "uialertcontroller",
        "_uialertcontrollerview",
        "axalert",
        "axsheet",
        "systemalert",
    )
)
FRAME_EXTS = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg"}
SKIP_BUILD_SUFFIXES = (
    "-compile.stderr",
    "-link.stderr",
    "-compile.stdout",
    "-link.stdout",
)
BINARY_EXTS = frozenset(
    (
        ".png",
        ".jpg",
        ".jpeg",
        ".mp4",
        ".mov",
        ".mkv",
        ".raw",
        ".rgba",
        ".gz",
        ".xz",
        ".zst",
        ".tar",
        ".tgz",
        ".zip",
        ".wav",
        ".bin",
        ".pyc",
        ".dylib",
        ".so",
        ".o",
    )
)

# Fallback redaction regexes if frostline_report is unavailable.
_FALLBACK_REDACT = (
    re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(rb"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(rb"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(rb"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(rb"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(rb"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}(?:\.[A-Za-z0-9_-]{5,})?\b"),
    re.compile(rb"(?i)authorization\s*:\s*(?:bearer\s+)?[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(rb"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(
        rb"-----BEGIN(?:[A-Z0-9 _-]+)?PRIVATE KEY-----.*?-----END(?:[A-Z0-9 _-]+)?PRIVATE KEY-----",
        re.S,
    ),
    re.compile(rb"(?i)\bcookie2?\s*:\s*[^\r\n]{1,4096}"),
    re.compile(rb"(?<=://)[^\s/@:]{1,128}:[^\s/@]{1,256}(?=@)"),
    re.compile(rb"Fl-[A-Za-z0-9_-]{12,}"),
)
_FALLBACK_ASSIGN = re.compile(
    rb"(?i)(\b(?:api[_-]?key|apikey|client[_-]?secret|secret[_-]?key|access[_-]?key|access[_-]?token|"
    rb'refresh[_-]?token|auth[_-]?token|password|passwd|pwd|token|secret)\b["\']?\s*[:=]\s*)'
    rb'("[^"]{1,128}"|\'[^\']{1,128}\'|[^\s"\'&,;}\]]{1,128})'
)
# ----------------------------------------------------------------------------------------------------
# Regexes for log/trace parsing
# ----------------------------------------------------------------------------------------------------
_RX = {
    "native_fault": re.compile(
        r"darling:\s+native-fault\s+tid=(\d{1,18})\s+signal=(\d{1,18})\s+code=(-?\d{1,18})\s+pc=0x([0-9A-Fa-f]{1,16})\s+lr=0x([0-9A-Fa-f]{1,16})"
    ),
    "nf_addr": re.compile(
        r"darling:\s+native-fault-addr\s+tid=(\d{1,18})\s+pid=(\d{1,18})\s+signal=(\d{1,18})\s+code=(-?\d{1,18})\s+addr=0x([0-9A-Fa-f]{1,16})(?:\s+exe=(\S+))?"
    ),
    "nf_symbol": re.compile(
        r"darling:\s+native-fault-symbol\s+tid=(\d{1,18})\s+what=(\S+)\s+addr=0x([0-9A-Fa-f]{1,16})\s+image=(\S+)\s+offset=0x([0-9A-Fa-f]{1,16})(?:\s+path=(.*))?$"
    ),
    "nf_frame": re.compile(
        r"darling:\s+native-fault-frame\s+tid=(\d{1,18})\s+frame=(\d{1,18})\s+fp=0x[0-9A-Fa-f]{1,16}\s+lr=0x([0-9A-Fa-f]{1,16})"
    ),
    "exit_trace": re.compile(
        r"darling:\s+exit-trace\s+status=(\d{1,18})\s+tid=(\d{1,18})\s+pc=0x([0-9A-Fa-f]{1,16})"
    ),
    "exit_frame": re.compile(
        r"darling:\s+exit-trace-frame\s+tid=(\d{1,18})\s+frame=(\d{1,18})\s+fp=0x[0-9A-Fa-f]{1,16}\s+lr=0x([0-9A-Fa-f]{1,16})"
    ),
    "abort_reason": re.compile(
        r"darling:\s+abort-reason\s+kind=(\S+)(?:\s+pid=(\d{1,18}))?\s+ns=(\d{1,18})\s+code=(\S+)\s+flags=(\S+)\s+reason=(.*)$"
    ),
    "fl_abort": re.compile(
        r"frostline-abort\s+pid=(\d{1,18})\s+caller=(\S+)(?:\s+frames=(\S+))?"
    ),
    "real_child": re.compile(
        r"linux-display\s+real-child\s+pid=(\d{1,18})\s+waited=(-?\d{1,18})\s+status=([0-9a-fA-F]{1,16})"
    ),
    "stage_image": re.compile(
        r"linux-display\s+bootstrap-stage\s+image\s+pid=(\d{1,18})\s+waited=(-?\d{1,18})\s+status=([0-9a-fA-F]{1,16})\s+killed=(\d{1,18})"
    ),
    "server_died": re.compile(
        r"^frostline-server-died pid=(\d{1,18}) status=(-?\d{1,18}) signal=(\S+) "
        r"generation=\d{1,18} t=[0-9.]+s teardown=(True|False)$"
    ),
    "daemon_spawn": re.compile(
        r"^linux-display\s+daemon-spawn\s+tag=(\S+)\s+pid=(\d{1,18})"
    ),
    "daemon_reaped": re.compile(
        r"^linux-display\s+daemon-reaped\s+idx=(\d{1,18})\s+(?:tag=(\S+)\s+)?waited=(-?\d{1,18})\s+status=([0-9a-fA-F]{1,16})"
    ),
    "launched_child": re.compile(
        r"linux-display\s+launched\s+actual-child\s+pid=(\d{1,18})"
    ),
    "ld_fatal": re.compile(r"linux-display\s+fatal\s+(\S+?)(?:=(-?\d{1,18}))?\s*$"),
    "xpc_bad": re.compile(r"(?i)\b1102\b|unknown service|not found|invalid|failed"),
    "xpc_1102_a": re.compile(
        r'(?i)\bbootstrap[_ ]look[_ ]?up(?:\s+of)?\s*(?:\(\s*)?["\']?([A-Za-z][A-Za-z0-9_.\-]{2,})["\']?'
    ),
    "xpc_1102_b": re.compile(
        r'(?i)\b(?:xpc|mach)\b[^"\'\n]{0,120}["\']([A-Za-z][A-Za-z0-9_.\-]{2,})["\']'
    ),
    "xpc_cocoa": re.compile(
        r'NSCocoaErrorDomain\s+Code=(409[79])(?:.{0,256}?(?:service|named)\s+["\']?([A-Za-z][A-Za-z0-9_.\-]{2,})["\']?)?'
    ),
    "checkin_fail": re.compile(
        r"Unable to bootstrap_check_in\(\) to namedDelegatePort '([^']+)'"
    ),
    "ds_mach_err": re.compile(
        r"darlingserver:\s+mach-msg-error\s+stage=(\S+)\s+mr=(\S+)\s+msgh_id=(-?\d{1,18})\s+port=(\S+)\s+pid=(\d{1,18})\s+n=(\d{1,18})"
    ),
    "unimpl_sys": re.compile(r"Unimplemented syscall \((-?\d{1,18})\)"),
    "unimpl_trap": re.compile(r"Unimplemented machdep trap \((-?\d{1,18})\)"),
    "unk_sys": re.compile(
        r"darling:\s+unknown-(syscall|machdep-trap)\s+nr=(-?\d{1,18})\s+n=(\d{1,18})\s+caller=(\S+)"
    ),
    "enosys": re.compile(
        r"\bENOSYS\b|Function not implemented|\berrno[=\s]+(?:78|38)\b"
    ),
    "fatal_text": re.compile(
        r'Terminating app due to uncaught exception\s+[\'"]?([^\n\'"]+)|Fatal error:\s*(.+)|Assertion failed:\s*(.+)|libc\+\+abi:\s*terminating([^\n]*)|BUG IN (?:CLIENT OF )?LIB\w+[^\n]*|Disconnect with invalid receive port|Invalid wlh state|EXC_(?:BAD_ACCESS|BREAKPOINT|CRASH|BAD_INSTRUCTION)[^\n]*'
    ),
    "js_fatal": re.compile(
        r"Unhandled JS Exception:\s*(.+)|RCTRedBox[^:\n]{0,256}:\s*(.+)"
    ),
    "sigtrace_hdr": re.compile(
        r"^SIG(\d{1,18})\s+t=(\S+)\s+sender_pid=(\d{1,18})\s+sender_tid=\d{1,18}\s+sender_comm=(\S+)\s+.*?target_pid=(\d{1,18})\s+target_comm=(\S+)\s+code=(-?\d{1,18})"
    ),
    "sigtrace_l3": re.compile(
        r"^SIG\s+sig=(\d{1,18})\s+target=(\d{1,18})\s+sender_pid=(\d{1,18})\s+sender_tid=\d{1,18}\s+comm=(\S+)\s+code=(-?\d{1,18})\s+.*?target_comm=(\S+)"
    ),
    "lldb_thread": re.compile(
        r'^\*\s*thread\s+#(\d{1,18})(?:,\s*tid\s*=\s*(0x[0-9a-fA-F]{1,16}|\d{1,18}))?(?:,\s*name\s*=\s*[\'"]([^\'"]+)[\'"])?.*?(?:stop reason\s*=\s*(.+))?$'
    ),
    "lldb_frame": re.compile(
        r"^\s*(?:\*\s*)?frame\s+#(\d{1,18}):\s*(0x[0-9a-fA-F]{1,16})\s+([^\s`]+)`([^+\n]+?)(?:\+\s*(\d{1,18}))?(?: at\s+\S+)?$"
    ),
    "gdb_sig": re.compile(r"Program received signal\s+(SIG[A-Z0-9]+)(?:,\s*(.+))?"),
    "gdb_frame": re.compile(
        r"^#(\d{1,18})\s+(?:(0x[0-9a-fA-F]{1,16})\s+in\s+)?([A-Za-z0-9_~:<>,.*&]+)\s*\([^)]*\)(?:\s+from\s+(\S+)|\s+at\s+(\S+))?"
    ),
    "crash_proc": re.compile(r"^Process:\s*([^\s\[][^\[]*)\[(\d{1,18})\]"),
    "crash_exc": re.compile(
        r"^Exception Type:\s+([A-Z0-9_]+)(?:\s*\((SIG[A-Z0-9]+)\))?"
    ),
    "crash_thread": re.compile(r"^Crashed Thread:\s+(\d{1,18})"),
    "crash_frame": re.compile(r"^(\d{1,18})\s+(\S+)\s+(0x[0-9a-fA-F]{1,16})\s+(.+)$"),
    "maps_line": re.compile(
        r"^([0-9a-fA-F]{1,16})-([0-9a-fA-F]{1,16})\s+(\S+)\s+([0-9a-fA-F]{1,16})\s+\S+\s+\d{1,18}\s*(.*)$"
    ),
    "nm_line": re.compile(r"^(?:0x)?([0-9a-fA-F]{1,16})\s+[A-Za-z]\s+(.+)$"),
    "img_off_sym": re.compile(r"^(\S+?)\+0x([0-9a-fA-F]{1,16})\s+(.+)$"),
    "plan_timeout": re.compile(
        r"(?i)plan[- ]?timeout|input\s+plan\s+\S+\s+timed?\s*out"
    ),
}
_LINE_PREFILTER = re.compile(
    r"frostline-(?:limit-hit|abort)|darling(?:server)?:|linux-display |Unimplemented |\bENOSYS\b|"
    r"Function not implemented|\berrno[=\s]+(?:78|38)\b|bootstrap|\b1102\b|NSCocoaErrorDomain|"
    r"\boom(?:[_-]kill)?\b|\bMemoryMax\b|Out of memory|\bpids\.max\b|\bTasksMax\b|Resource temporarily unavailable|"
    r"crash[- ]?loop|respawn|restarting daemon|Terminating app|Fatal error:|Assertion failed|"
    r"libc\+\+abi|BUG IN |Disconnect with invalid|Invalid wlh|\bEXC_|Unhandled JS|RCTRedBox|"
    r"plan[- ]?timeout|\btimed?\s*out\b|^SIG(?:\d+|\s)|^\*\s*thread #|^\s*(?:\*\s*)?frame #|"
    r"Program received signal|^#\d+\s|^Process:\s|^Exception Type:|^Crashed Thread:|\bxpc\b|\bmach\b",
    re.I,
)


def _iso(ts: str | float | None) -> str | None:
    if ts is None:
        return None
    try:
        return datetime.datetime.fromtimestamp(float(ts), datetime.UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    except (TypeError, ValueError, OSError):
        return None


def _syscall_name(nr: int) -> str:
    return _BSD_SYSCALLS_FALLBACK.get(nr, f"syscall_{nr:d}")


def _decode_wait_status(hexstr: str) -> Record:
    try:
        st = int(hexstr, 16)
    except ValueError:
        return {}
    if st & 0x7F == 0:
        return {"exit_code": (st >> 8) & 0xFF}
    if st & 0xFF == 0x7F:
        return {"stopped": (st >> 8) & 0xFF}
    sig = st & 0x7F
    return {
        "signal": sig,
        "signame": SIGNALS.get(sig, f"SIG{sig:d}"),
        "core": bool(st & 0x80),
    }


def _decode_exit_trace_status(n: str | int) -> Record:
    n = int(n)
    if n > 128:
        sig = n - 128
        return {
            "signal": sig,
            "signame": SIGNALS.get(sig, f"SIG{sig:d}"),
            "exit_code": n,
        }
    return {"exit_code": n}


# ----------------------------------------------------------------------------------------------------
# Redaction helpers (always scrub BEFORE cutting!)
# ----------------------------------------------------------------------------------------------------
def scrub_bytes(data: bytes, secrets: Iterable[str | bytes] = ()) -> bytes:
    if not data:
        return data
    # Avoid rescanning the same suffix for repeated private-key or text-command markers.
    if (
        b"-----BEGIN" in data and b"PRIVATE KEY-----" in data
    ) or b"frostline-text-cmd " in data:
        return b"<redacted>"
    if _FR is not None:
        return _FR.scrub_bytes(data, secrets=secrets, redact_ip_email=False)
    vals = sorted(
        {
            v.encode("utf-8", "replace") if isinstance(v, str) else bytes(v)
            for v in secrets
            if v
        },
        key=len,
        reverse=True,
    )
    out = data
    for v in vals:
        out = out.replace(v, b"<redacted>")
    out = _FALLBACK_ASSIGN.sub(lambda m: m.group(1) + b"<redacted>", out)
    for rx in _FALLBACK_REDACT:
        out = rx.sub(b"<redacted>", out)
    return out


def scrub_str(
    text: object, secrets: Iterable[str | bytes] = (), max_len: int | None = None
) -> str | None:
    if text is None:
        return None
    text = str(text)
    # Omitting a long field preserves redaction across every output boundary.
    if len(text) > MAX_LINE_BYTES:
        return "<redacted>"[:max_len]
    raw = text.encode("utf-8", "replace")
    if len(raw) > MAX_LINE_BYTES:
        return "<redacted>"[:max_len]
    cleaned = scrub_bytes(raw, secrets).decode("utf-8", "replace")
    if max_len is not None and len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3] + "..." if max_len > 3 else cleaned[:max_len]
    return cleaned


def _is_pem_body(line: str) -> bool:
    line = line.strip()
    return (
        not line
        or line.startswith(("Proc-Type:", "DEK-Info:"))
        or (
            len(line) >= 16
            and all(
                c in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/="
                for c in line
            )
        )
    )


def _scrub_recursive(obj: JsonValue, secrets: Iterable[str | bytes] = ()) -> JsonValue:
    """Defense-in-depth scrub across every string in the final JSON payload."""
    if isinstance(obj, str):
        return scrub_str(obj, secrets)
    if isinstance(obj, list):
        return [_scrub_recursive(v, secrets) for v in obj]
    if isinstance(obj, dict):
        return {k: _scrub_recursive(v, secrets) for k, v in obj.items()}
    return obj


# ----------------------------------------------------------------------------------------------------
# Symlink-safe, root-confined file reader
# ----------------------------------------------------------------------------------------------------
_JSON_MARKERS = re.compile(r'\\.|["{}\[\]]', re.DOTALL)


def _check_json_depth(text: str, budget: ScanBudget) -> None:
    depth = 0
    quoted = False
    for index, match in enumerate(_JSON_MARKERS.finditer(text)):
        if index % 1024 == 0 and not budget.time_left():
            raise ValueError("analysis deadline reached")
        marker = match[0]
        if marker == '"':
            quoted = not quoted
        elif not quoted and marker in ("{", "["):
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise ValueError("JSON nesting exceeds limit")
        elif not quoted and marker in ("}", "]"):
            depth -= 1
            if depth < 0:
                raise ValueError("invalid JSON")


def _bootstrap_reply_fields(line: str) -> dict[str, str]:
    _, marker, payload = line.partition("linux-display bootstrap-reply ")
    if not marker:
        return {}
    words = payload.split()
    if len(words) < 2:
        return {}
    routine, service = words[:2]
    if not routine.startswith("routine=") or not service.startswith("service="):
        return {}
    fields = {"service": service[len("service=") :]}
    for word in words[2:]:
        key, sep, value = word.partition("=")
        if key in ("error", "rc", "sender") and sep:
            fields.setdefault(key, value)
    return fields


class ScanBudget:
    def __init__(self) -> None:
        self.deadline = time.monotonic() + ANALYSIS_SECONDS
        self.truncated = False
        self.truncated_lines = 0
        self.entries = 0
        self.errors = {}

    def time_left(self) -> bool:
        if time.monotonic() >= self.deadline:
            self.truncated = True
            return False
        return True

    def artifact_error(self, file: str, reason: str) -> None:
        if len(self.errors) < NOTES_CAP:
            self.errors.setdefault(file, reason)
        else:
            self.truncated = True


def _mount_id(fd: int) -> str | None:
    # st_dev alone cannot detect a bind mount of another directory on the same filesystem.
    with open(f"/proc/self/fdinfo/{fd:d}") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                return line
    raise OSError("mount identity unavailable")


class SafeRoot:
    """Read-only, descriptor-relative view of a single run or controller directory."""

    def __init__(
        self,
        root_path: str | os.PathLike[str],
        label: str = "",
        refused: list[str] | None = None,
        budget: ScanBudget | None = None,
    ) -> None:
        self.raw = Path(os.path.abspath(root_path))
        self.label = label
        self.refused = refused if refused is not None else []
        self.budget = budget if budget is not None else ScanBudget()
        self.real = os.path.realpath(self.raw)
        if self.real != str(self.raw):
            self._record_refusal(self.raw.name)
            raise PermissionError(f"refused symlinked root directory: {self.raw.name}")
        self.identity = os.lstat(self.raw)
        if not stat.S_ISDIR(self.identity.st_mode):
            raise FileNotFoundError(f"not a directory: {self.raw}")

    def _record_refusal(self, rel: str) -> None:
        if len(self.refused) < REFUSED_SYMLINKS_CAP and rel not in self.refused:
            self.refused.append(rel)

    def _refuse_file(self, rel: str, st: os.stat_result) -> bool:
        if st.st_dev != self.identity.st_dev or (
            stat.S_ISREG(st.st_mode) and st.st_nlink != 1
        ):
            self.budget.artifact_error(
                self.display_rel(rel), "refused hardlink or filesystem boundary"
            )
            return True
        return False

    def display_rel(self, rel: str) -> str:
        return (f"{self.label}/{rel}") if self.label else rel

    def _root_fd(self) -> int:
        fd = os.open(self.real, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if (
                not os.path.samestat(os.fstat(fd), self.identity)
                or os.readlink(f"/proc/self/fd/{fd:d}") != self.real
            ):
                raise PermissionError("run root changed")
            return fd
        except OSError:
            os.close(fd)
            raise

    def _open(self, rel: str, *, directory: bool = False) -> int | None:
        parts = rel.split("/")
        if any(p in ("", ".", "..") for p in parts):
            return None
        try:
            fd = self._root_fd()
        except OSError:
            return None
        try:
            root_mount = _mount_id(fd)
            for index, part in enumerate(parts):
                path = "/".join(parts[: index + 1])
                st = os.stat(part, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISLNK(st.st_mode):
                    self._record_refusal(self.display_rel(path))
                    return None
                want_dir = directory or index < len(parts) - 1
                if self._refuse_file(path, st) or not (
                    stat.S_ISDIR if want_dir else stat.S_ISREG
                )(st.st_mode):
                    return None
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                child = os.open(
                    part, flags | (os.O_DIRECTORY if want_dir else 0), dir_fd=fd
                )
                os.close(fd)
                fd = child
                fst = os.fstat(fd)
                if (
                    not os.path.samestat(st, fst)
                    or _mount_id(fd) != root_mount
                    or os.readlink(f"/proc/self/fd/{fd:d}")
                    != os.path.join(self.real, path)
                ):
                    self.budget.artifact_error(
                        self.display_rel(path),
                        "refused inode or mount outside the run root",
                    )
                    return None
                if self._refuse_file(path, fst):
                    return None
            result, fd = fd, None
            return result
        except OSError:
            return None
        finally:
            if fd is not None:
                os.close(fd)

    def walk_files(self, max_depth: int = 5) -> Iterator[tuple[str, os.stat_result]]:
        queue = collections.deque([("", 0)])
        while queue and self.budget.time_left():
            rel_dir, depth = queue.popleft()
            try:
                fd = self._open(rel_dir, directory=True) if rel_dir else self._root_fd()
            except OSError:
                continue
            if fd is None:
                continue
            try:
                with os.scandir(fd) as entries:
                    for entry in entries:
                        self.budget.entries += 1
                        if self.budget.entries > MAX_DISCOVERY_ENTRIES:
                            self.budget.truncated = True
                            return
                        if not self.budget.time_left():
                            return
                        name = entry.name
                        if name in ("__pycache__", "doctor", "doctor-out"):
                            continue
                        rel = os.path.join(rel_dir, name)
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if stat.S_ISLNK(st.st_mode):
                            self._record_refusal(self.display_rel(rel))
                        elif self._refuse_file(rel, st):
                            continue
                        elif (
                            stat.S_ISDIR(st.st_mode)
                            and not name.startswith(".")
                            and depth < max_depth
                        ):
                            queue.append((rel, depth + 1))
                        elif stat.S_ISREG(st.st_mode):
                            yield rel, st
            except OSError:
                continue
            finally:
                os.close(fd)

    def read_json_text(self, rel: str, max_bytes: int = MAX_JSON_BYTES) -> str | None:
        """Read one complete JSON artifact and validate its nesting before decoding."""
        if not self.budget.time_left():
            return None
        fd = self._open(rel)
        if fd is None:
            return None
        try:
            with os.fdopen(fd, "rb") as stream:
                if os.fstat(stream.fileno()).st_size > max_bytes:
                    self.budget.truncated = True
                    raise ValueError("JSON artifact exceeds byte limit")
                raw = stream.read(max_bytes + 1)
            if len(raw) > max_bytes:
                self.budget.truncated = True
                raise ValueError("JSON artifact exceeds byte limit")
            return raw.decode("utf-8", "replace")
        except (OSError, ValueError) as exc:
            self.budget.artifact_error(
                self.display_rel(rel),
                str(exc) if isinstance(exc, ValueError) else "read failed",
            )
            return None

    def read_json(self, rel: str, max_bytes: int = MAX_JSON_BYTES) -> JsonValue:
        raw = self.read_json_text(rel, max_bytes)
        return self.parse_json(rel, raw) if raw is not None else None

    def parse_json(self, rel: str, raw: str, line: int | None = None) -> JsonValue:
        try:
            _check_json_depth(raw, self.budget)
            return json.loads(raw)
        except (ValueError, RecursionError) as exc:
            reason = (
                str(exc)
                if str(exc)
                in ("JSON nesting exceeds limit", "analysis deadline reached")
                else "invalid JSON"
            )
            if line is not None:
                reason = f"line {line:d}: {reason}"
            self.budget.artifact_error(self.display_rel(rel), reason)
            return None

    def read_jsonl(self, rel: str) -> Iterator[tuple[int, Record]]:
        text = self.read_json_text(rel)
        if text is not None:
            for line, row in enumerate(io.StringIO(text), 1):
                if not self.budget.time_left():
                    break
                if row.strip():
                    doc = self.parse_json(rel, row, line)
                    if isinstance(doc, dict):
                        yield line, doc

    def read_lines_bounded(self, rel: str) -> list[tuple[int, str]]:
        """Return complete bounded log lines, with exact head/tail citations."""
        if not self.budget.time_left():
            return []
        fd = self._open(rel)
        if fd is None:
            return []
        try:
            with os.fdopen(fd, "rb") as f:
                size = os.fstat(f.fileno()).st_size
                if size <= MAX_FILE_BYTES:
                    raw = f.read(MAX_FILE_BYTES + 1)
                    if len(raw) > MAX_FILE_BYTES:
                        self.budget.truncated = True
                        raw = raw[:MAX_FILE_BYTES].rpartition(b"\n")[0]
                    chunks = [(1, raw)]
                else:
                    self.budget.truncated = True
                    head = f.read(HEAD_SLICE_BYTES)
                    tail_start = size - TAIL_SLICE_BYTES
                    chunks = [(1, head.rpartition(b"\n")[0])]
                    if size <= MAX_LOG_READ_BYTES:
                        middle = f.read(tail_start - len(head))
                        tail = f.read(TAIL_SLICE_BYTES)
                        tail_line = head.count(b"\n") + middle.count(b"\n") + 1
                        if not (middle or head).endswith(b"\n"):
                            tail = tail.partition(b"\n")[2]
                            tail_line += 1
                        chunks.append((tail_line, tail))
            if b"\x00" in chunks[0][1][:512]:
                return []
        except OSError:
            self.budget.artifact_error(self.display_rel(rel), "read failed")
            return []

        pairs = []
        for base, chunk in chunks:
            private_key = False
            for line, raw in enumerate(io.BytesIO(chunk), base):
                if not self.budget.time_left():
                    break
                raw = raw.rstrip(b"\r\n")
                if len(raw) > MAX_LINE_BYTES:
                    # Omit the entire line. A cut could expose the prefix of a secret.
                    self.budget.truncated = True
                    self.budget.truncated_lines += 1
                if b"-----BEGIN" in raw and b"PRIVATE KEY-----" in raw:
                    private_key = b"-----END" not in raw
                    continue
                if b"-----END" in raw and b"PRIVATE KEY-----" in raw:
                    private_key = False
                    while pairs and _is_pem_body(pairs[-1][1]):
                        pairs.pop()
                    continue
                if private_key and _is_pem_body(raw.decode("ascii", "replace")):
                    continue
                private_key = False
                if raw and len(raw) <= MAX_LINE_BYTES:
                    pairs.append((line, raw.decode("utf-8", "replace")))
        return pairs


# ----------------------------------------------------------------------------------------------------
# Symbolization (run-local /proc maps + shared-cache symbol maps + KNOWN_SITES)
# ----------------------------------------------------------------------------------------------------
class SymbolTable:
    """Fast run-local symbolizer backed by /proc maps snapshots, symbol map files, and KNOWN_SITES."""

    def __init__(self) -> None:
        self.maps = []  # sorted [(lo, hi, image, base, rel)]
        self.by_image_off = {}  # (image, off) -> symbol
        self.by_image_sorted = {}  # image -> (sorted_offs, [syms])
        self.by_addr = {}  # addr_int -> (image, symbol)

    def load_maps(self, root: SafeRoot, rel: str) -> None:
        lines = root.read_lines_bounded(rel)
        regions = []
        bases = {}
        for _, line in lines:
            if not root.budget.time_left():
                break
            m = _RX["maps_line"].match(line)
            if not m or not m.group(5).startswith("/"):
                continue
            lo, hi = int(m.group(1), 16), int(m.group(2), 16)
            path = m.group(5).strip()
            regions.append((lo, hi, path))
            bases[path] = min(lo, bases.get(path, lo))
        for lo, hi, path in regions:
            img = _basename_image(path)
            self.maps.append((lo, hi, img, bases[path], root.display_rel(rel)))
        self.maps.sort(key=lambda x: x[0])

    def load_symbol_map(self, root: SafeRoot, rel: str) -> None:
        name = os.path.basename(rel).lower()
        if name.endswith(".json"):
            doc = root.read_json(rel, max_bytes=MAX_MAPS_BYTES)
            if not isinstance(doc, dict):
                return
            # Shape 1: {"images": {"libxpc.dylib": {"0x34f44": "sym"}} } or {"libxpc.dylib": {"0x34f44": "sym"}}
            images = doc.get("images")
            container = images if isinstance(images, dict) else doc
            for key, val in container.items():
                if not root.budget.time_left():
                    break
                if isinstance(val, dict):
                    img = _basename_image(key)
                    for off_s, sym in val.items():
                        if not root.budget.time_left():
                            break
                        off = _parse_int(off_s)
                        if off is not None and isinstance(sym, str) and sym:
                            self.by_image_off[(img, off)] = sym
                elif isinstance(val, str) and val:
                    addr = _parse_int(key)
                    if addr is not None:
                        self.by_addr[addr] = (None, val)
            self._rebuild_sorted()
            return

        # Text symbol map: "image+0xoff symbol" or "0xaddr T symbol" (nm format)
        cur_image = None
        for _, line in root.read_lines_bounded(rel):
            if not root.budget.time_left():
                break
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s.endswith(":") and " " not in s:
                cur_image = _basename_image(s[:-1])
                continue
            m = _RX["img_off_sym"].match(s)
            if m:
                self.by_image_off[
                    (_basename_image(m.group(1)), int(m.group(2), 16))
                ] = m.group(3).strip()
                continue
            m = _RX["nm_line"].match(s)
            if m:
                addr = int(m.group(1), 16)
                sym = m.group(2).strip()
                if cur_image:
                    self.by_image_off[(cur_image, addr)] = sym
                else:
                    self.by_addr[addr] = (None, sym)
        self._rebuild_sorted()

    def _rebuild_sorted(self) -> None:
        grouped = collections.defaultdict(list)
        for (img, off), sym in self.by_image_off.items():
            grouped[img].append((off, sym))
        self.by_image_sorted = {}
        for img, items in grouped.items():
            items.sort()
            self.by_image_sorted[img] = ([o for o, _ in items], [s for _, s in items])

    def lookup_image_offset(
        self, image: str | None, offset: int | None
    ) -> tuple[str | None, str | None]:
        if not image or offset is None:
            return None, None
        img = _basename_image(image)
        if (img, offset) in self.by_image_off:
            return self.by_image_off[(img, offset)], "shared-cache-map"
        if img in self.by_image_sorted:
            offs, syms = self.by_image_sorted[img]
            i = bisect.bisect_right(offs, offset) - 1
            if i >= 0 and offset - offs[i] <= 0x40000:
                delta = offset - offs[i]
                sym = syms[i] if delta == 0 else f"{syms[i]}+0x{delta:x}"
                return sym, "shared-cache-map"
        if img is not None and (img, offset) in KNOWN_SITES:
            return KNOWN_SITES[(img, offset)][0], "known-site"
        return None, None

    def symbolize_addr(self, addr: int) -> Record:
        a = addr & 0xFFFFFFFFFFFF
        if a in self.by_addr:
            img, sym = self.by_addr[a]
            return {
                "address": f"0x{a:x}",
                "image": img,
                "offset": None,
                "symbol": sym,
                "symbolized_by": "shared-cache-map",
            }
        if self.maps:
            i = bisect.bisect_right(self.maps, (a, float("inf"))) - 1
            for j in range(i, max(i - 64, -1), -1):
                lo, hi, img, base, _ = self.maps[j]
                if lo <= a < hi:
                    off = a - base
                    sym, how = self.lookup_image_offset(img, off)
                    return {
                        "address": f"0x{a:x}",
                        "image": img,
                        "offset": f"0x{off:x}",
                        "symbol": sym,
                        "symbolized_by": how or "maps",
                    }
                if hi < a - (1 << 32):
                    break
        return {
            "address": f"0x{a:x}",
            "image": None,
            "offset": None,
            "symbol": None,
            "symbolized_by": "raw",
        }


def _basename_image(path: str | None) -> str | None:
    s = str(path or "").strip()
    if not s:
        return None
    s = s.rstrip("/")
    return s.rsplit("/", 1)[-1]


def _parse_int(val: object) -> int | None:
    if isinstance(val, int):
        return val
    if not isinstance(val, str):
        return None
    s = val.strip()
    if len(s) > 32:
        return None
    try:
        return int(s, 16) if s.lower().startswith("0x") else int(s)
    except ValueError:
        return None


# ----------------------------------------------------------------------------------------------------
# UI / AX Tree summarization & last 3 captured frames
# ----------------------------------------------------------------------------------------------------
def _is_secure(node: Record) -> bool:
    return any(
        node.get(key) in (True, "True", "true")
        for key in ("secure", "isSecure", "secureTextEntry")
    )


def _redact_tree_obj(
    obj: JsonValue, secrets: Iterable[str | bytes], budget: ScanBudget
) -> bool:
    """Remove secure node content before summaries or excerpts can use it."""
    pending = [obj]
    while pending:
        if not budget.time_left():
            return False
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(node)
        elif isinstance(node, dict):
            if _is_secure(node):
                keep = {
                    key: node[key]
                    for key in ("id", "type")
                    if isinstance(node.get(key), str)
                }
                keep.update(
                    {
                        key: True
                        for key in (
                            "focused",
                            "hasFocus",
                            "isFocused",
                            "firstResponder",
                            "isFirstResponder",
                        )
                        if node.get(key) is True
                    }
                )
                frame = _node_frame(node)
                if frame is not None:
                    keep["frame"] = frame
                node.clear()
                node.update(keep, secure=True, value="<redacted>", label="<redacted>")
            for key, value in node.items():
                if isinstance(value, str):
                    node[key] = scrub_str(value, secrets, max_len=200)
                else:
                    pending.append(value)
    return True


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _dict(value: object) -> Record:
    return value if isinstance(value, dict) else {}


def _node_frame(n: Record) -> list[int | float] | None:
    f = n.get("frame") or n.get("f") or n.get("rect")
    if isinstance(f, list) and len(f) == 4:
        return (
            f
            if all(
                (type(v) is int or (type(v) is float and math.isfinite(v))) for v in f
            )
            else None
        )
    if isinstance(f, dict) and all(k in f for k in ("x", "y", "w", "h")):
        return _node_frame({"frame": [f[k] for k in ("x", "y", "w", "h")]})
    if isinstance(f, dict) and all(k in f for k in ("x", "y", "width", "height")):
        return _node_frame({"frame": [f[k] for k in ("x", "y", "width", "height")]})
    return None


def _summarize_ui_tree(
    tree_obj: JsonValue,
    source_rel: str,
    secrets: Iterable[str | bytes],
    budget: ScanBudget,
) -> Record:
    if not _redact_tree_obj(tree_obj, secrets, budget):
        return {}
    clean = tree_obj
    flat_nodes = []

    def flatten(node: JsonValue, depth: int = 0) -> None:
        if not budget.time_left():
            return
        if isinstance(node, list):
            for x in node:
                flatten(x, depth)
            return
        if not isinstance(node, dict):
            return
        flat_nodes.append((depth, node))
        for ch_key in ("children", "subviews", "elements"):
            ch = node.get(ch_key)
            if isinstance(ch, list):
                for x in ch:
                    flatten(x, depth + 1)

    if isinstance(clean, dict) and isinstance(clean.get("nodes"), list):
        flatten(clean["nodes"], 0)
    elif isinstance(clean, list):
        flatten(clean, 0)
    elif isinstance(clean, dict):
        flatten(clean, 0)

    focused = None
    alerts = []
    top_views = []
    for depth, n in flat_nodes:
        if not budget.time_left():
            break
        ntype = str(
            n.get("type") or n.get("role") or n.get("cls") or n.get("class") or ""
        ).strip()
        label = scrub_str(
            n.get("label") or n.get("title") or n.get("text"), secrets, max_len=140
        )
        nid = scrub_str(
            n.get("id") or n.get("identifier") or n.get("testID"), secrets, max_len=100
        )
        val = (
            scrub_str(n.get("value"), secrets, max_len=100)
            if n.get("value") is not None
            else None
        )
        is_sec = _is_secure(n)
        frame = _node_frame(n)

        # Focused element detection
        traits = n.get("traits") or []
        traits_s = (
            " ".join(str(t).lower() for t in traits)
            if isinstance(traits, list)
            else str(traits).lower()
        )
        is_focused = any(
            bool(n.get(k))
            for k in (
                "focused",
                "hasFocus",
                "isFocused",
                "firstResponder",
                "isFirstResponder",
            )
        ) or ("focused" in traits_s or "editing" in traits_s)
        if focused is None and is_focused:
            focused = {
                "type": ntype or None,
                "label": label,
                "id": nid,
                "value": "<redacted>"
                if is_sec and val not in (None, "<redacted>")
                else val,
                "frame": frame,
                "secure": bool(is_sec),
            }

        # Visible alerts / sheets detection
        low_type = ntype.lower()
        is_alert = (
            low_type in SYSTEM_ALERT_TYPES
            or "alert" in low_type
            or "sheet" in low_type
            or bool(n.get("systemAlert"))
            or bool(n.get("isAlert"))
        )
        if is_alert and len(alerts) < ALERTS_CAP:
            btns = []
            raw_btns = n.get("buttons") or []
            if isinstance(raw_btns, list):
                btns = [
                    scrub_str(
                        b.get("label") if isinstance(b, dict) else b,
                        secrets,
                        max_len=80,
                    )
                    for b in raw_btns[:8]
                ]
            if not btns and isinstance(n.get("children"), list):
                for ch in n["children"][:64]:
                    if isinstance(ch, dict) and (
                        ch.get("button")
                        or "button"
                        in str(ch.get("type") or ch.get("role") or "").lower()
                    ):
                        bl = scrub_str(
                            ch.get("label") or ch.get("title") or ch.get("text"),
                            secrets,
                            max_len=80,
                        )
                        if bl:
                            btns.append(bl)
            alerts.append(
                {
                    "type": "sheet" if "sheet" in low_type else "alert",
                    "title": scrub_str(n.get("title") or label, secrets, max_len=140),
                    "message": scrub_str(
                        n.get("message") or n.get("body"), secrets, max_len=200
                    ),
                    "buttons": [b for b in btns if b][:8],
                    "frame": frame,
                }
            )

        # Top-level view hierarchy summary (depth <= 1, bounded)
        if depth <= 1 and len(top_views) < TOP_VIEWS_CAP:
            ch = n.get("children") or n.get("subviews") or n.get("elements")
            row = {"type": ntype or "view", "label": label, "id": nid, "frame": frame}
            if isinstance(ch, list):
                row["child_count"] = len(ch)
            if n.get("button") is True:
                row["button"] = True
            top_views.append(row)

    # Also capture explicit top-level `alerts` key if the tree JSON carries one (e.g. Frostline look/wait-for)
    if isinstance(clean, dict) and isinstance(clean.get("alerts"), list):
        for al in clean["alerts"]:
            if len(alerts) >= ALERTS_CAP:
                break
            if isinstance(al, dict):
                alerts.append(
                    {
                        "type": str(al.get("type") or "alert"),
                        "title": scrub_str(
                            al.get("title") or al.get("label"), secrets, max_len=140
                        ),
                        "message": scrub_str(al.get("message"), secrets, max_len=200),
                        "buttons": [
                            scrub_str(b, secrets, max_len=80)
                            for b in _list(al.get("buttons"))[:8]
                        ],
                        "frame": _node_frame(al),
                    }
                )
            elif isinstance(al, str):
                alerts.append(
                    {
                        "type": "alert",
                        "title": scrub_str(al, secrets, max_len=140),
                        "message": None,
                        "buttons": [],
                        "frame": None,
                    }
                )

    return {
        "available": bool(flat_nodes or alerts),
        "tree_source": source_rel,
        "focused_element": focused,
        "visible_alerts": alerts,
        "top_level_views": top_views,
        "node_count": len(flat_nodes),
    }


# ----------------------------------------------------------------------------------------------------
# Main forensic analyzer
# ----------------------------------------------------------------------------------------------------
def _file_priority(rel: str) -> int:
    base = os.path.basename(rel).lower()
    if base in (
        "stderr.log",
        "server.log",
        "stdout.log",
        "run-sh.log",
        "supervisor.log",
    ):
        return 0
    if base in (
        "session.json",
        "result.json",
        "timeline.jsonl",
        "agent-calls.jsonl",
        "memory.events",
        "pids.events",
    ):
        return 1
    if (
        base.endswith((".ips", ".crash", ".stacks", ".gdb", ".lldb"))
        or "sigtrace" in base
        or "sigkill" in base
    ):
        return 2
    if "maps" in base or "sym" in base:
        return 3
    if base.endswith((".stderr", ".log", ".out", ".jsonl")):
        return 4
    return 5


def _parse_ips_crash(
    text: str,
    rel: str,
    syms: SymbolTable,
    secrets: Iterable[str | bytes],
    budget: ScanBudget,
) -> Record | None:
    """Parse Apple .ips JSON crash report (two-object or single-object)."""
    text = text.strip()
    _check_json_depth(text, budget)
    if not text:
        return None
    objs = []
    dec = json.JSONDecoder()
    idx = 0
    while idx < len(text) and budget.time_left():
        while idx < len(text) and text[idx].isspace():
            idx += 1
        if idx >= len(text):
            break
        try:
            obj, end = dec.raw_decode(text, idx)
            if isinstance(obj, dict):
                objs.append(obj)
            idx = end
        except (ValueError, RecursionError) as exc:
            raise ValueError("invalid IPS JSON") from exc
    if not objs:
        return None
    body = objs[-1]
    hdr = objs[0] if len(objs) > 1 else {}
    exc = _dict(body.get("exception"))
    sig_name = exc.get("signal") or hdr.get("signal")
    exc_type = exc.get("type") or hdr.get("exception_type")
    sig_num = SIG_BY_NAME.get(str(sig_name or "").upper())
    fault_idx = body.get("faultingThread")
    threads = body.get("threads") if isinstance(body.get("threads"), list) else []
    used = body.get("usedImages") if isinstance(body.get("usedImages"), list) else []
    frames = []
    thread_info = None
    if isinstance(fault_idx, int) and 0 <= fault_idx < len(threads):
        th = _dict(threads[fault_idx])
        thread_info = {
            "tid": th.get("id"),
            "name": scrub_str(th.get("name") or th.get("queue"), secrets, 80),
            "index": fault_idx,
        }
        for i, fr in enumerate(_list(th.get("frames"))[:STACK_CAP]):
            if not isinstance(fr, dict):
                continue
            img_idx = fr.get("imageIndex")
            img = (
                _dict(used[img_idx])
                if isinstance(img_idx, int) and 0 <= img_idx < len(used)
                else {}
            )
            img_name = _basename_image(img.get("name") or img.get("path"))
            off = fr.get("imageOffset")
            base = img.get("base")
            addr = (
                (base + off) if isinstance(base, int) and isinstance(off, int) else None
            )
            sym = fr.get("symbol")
            how = "ips" if sym else "maps"
            if not sym and img_name and isinstance(off, int):
                sym, h2 = syms.lookup_image_offset(img_name, off)
                if h2:
                    how = h2
            frames.append(
                {
                    "index": i,
                    "address": (f"0x{addr:x}") if addr is not None else None,
                    "image": img_name,
                    "offset": (f"0x{off:x}") if isinstance(off, int) else None,
                    "symbol": scrub_str(sym, secrets, 180) if sym else None,
                    "symbolized_by": how,
                    "source": f"{rel}:1",
                }
            )
    proc_name = scrub_str(
        body.get("procName") or hdr.get("app_name") or hdr.get("procName"), secrets, 80
    )
    return {
        "kind": "abort" if sig_num == 6 else "crash",
        "signal": {
            "number": sig_num,
            "name": sig_name or (SIGNALS.get(sig_num) if sig_num else None),
            "code": exc.get("codes"),
        }
        if (sig_name or sig_num)
        else None,
        "fault_address": scrub_str(
            exc.get("fault_address") or exc.get("address"), secrets, 40
        ),
        "abort_reason": scrub_str(
            _dict(body.get("termination")).get("indicator") or exc_type, secrets, 200
        ),
        "process": {
            "name": proc_name or "app",
            "pid": body.get("pid") or hdr.get("pid"),
            "role": "daemon" if (proc_name in DAEMON_PROCS) else "app",
        },
        "thread": thread_info,
        "frames": frames,
        "file": rel,
        "line": 1,
        "excerpt": scrub_str(
            "{} {} in {}".format(exc_type or "IPS", sig_name or "", proc_name or "app"),
            secrets,
            EXCERPT_MAX,
        ),
    }


def _match_signature(frames: list[Record], texts: Iterable[str | None]) -> str | None:
    for fr in frames:
        img = fr.get("image")
        off = _parse_int(fr.get("offset"))
        if img and off is not None and (img, off) in KNOWN_SITES:
            return KNOWN_SITES[(img, off)][1]
    blob = " ".join(
        [str(fr.get("symbol") or "") for fr in frames] + [str(t or "") for t in texts]
    )
    for rx, sid in SIG_BY_SYMBOL:
        if rx.search(blob):
            return sid
    return None


def _is_daemon_name(name: str | None) -> bool:
    if not name:
        return False
    low = str(name).lower()
    return (
        name in DAEMON_PROCS
        or low.startswith(("displayhost", "darlingserver"))
        or low.endswith("d")
        and low in {x.lower() for x in DAEMON_PROCS}
    )


def _runner_controller(
    root: SafeRoot, controller_state: Path | None
) -> SafeRoot | None:
    # Only verified agent runs may link to a controller in a host-owned directory.
    if controller_state is None:
        return None
    parent = controller_state / "controller-runs"
    for _, row in root.read_jsonl("run/launch.stdout"):
        path = row.get("controller")
        if row.get("installed") is not True or not isinstance(path, str):
            continue
        path = Path(path)
        if path.parent != parent or not re.fullmatch(
            r"app-h85-I-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}", path.name
        ):
            continue
        try:
            if path.resolve(strict=True) != path:
                continue
            return SafeRoot(
                path, label="controller", refused=root.refused, budget=root.budget
            )
        except OSError:
            return None
    return None


def analyze_run(
    run_dir: str | os.PathLike[str],
    *,
    device: str | None = None,
    session: Record | None = None,
    extra_roots: dict[str, str] | None = None,
    controller_state: Path | None = None,
    secrets: Iterable[str | bytes] = (),
) -> Record:
    """Analyze a Frostline run directory and return the structured autopsy dict."""
    t0 = time.monotonic()
    budget = ScanBudget()
    refused_symlinks = []
    notes = []
    main_root = SafeRoot(run_dir, refused=refused_symlinks, budget=budget)
    roots = [main_root]
    seen_reals = {main_root.real}
    for label, path in (extra_roots or {}).items():
        if not path:
            continue
        try:
            sr = SafeRoot(path, label=label, refused=refused_symlinks, budget=budget)
            if sr.real not in seen_reals:
                seen_reals.add(sr.real)
                roots.append(sr)
        except (OSError, PermissionError) as e:
            if len(notes) < NOTES_CAP:
                notes.append(f"skipped {label}: {type(e).__name__}")

    # Phase 1: discover all non-symlink files safely across roots
    discovered: list[
        tuple[int, SafeRoot, str, os.stat_result | None]
    ] = []  # (priority, root, rel, st)
    frame_candidates = []  # (mtime, display_rel, kind, size)
    tree_candidates = []  # (mtime, root, rel)
    maps_files = []
    symmap_files = []
    ips_files = []

    for r in roots:
        for rel, st in r.walk_files():
            base = os.path.basename(rel)
            low = base.lower()
            ext = os.path.splitext(low)[1]
            disp = r.display_rel(rel)
            if disp.startswith("controller/"):
                continue

            # Frame / retained JPEG discovery
            kind = FRAME_EXTS.get(ext) or {
                "viewer-last-frame.bin": "viewer-frame",
                "display.rgba": "rgba",
            }.get(low)
            if kind:
                fd = r._open(rel)
                if fd is not None:
                    with os.fdopen(fd, "rb") as frame:
                        st = os.fstat(frame.fileno())
                    frame_candidates.append((st.st_mtime, disp, kind, st.st_size))
                continue

            # UI / AX tree discovery
            if ext == ".json" and (
                "tree" in low or low in ("ui-tree.json", "ax-tree.json")
            ):
                tree_candidates.append((st.st_mtime, r, rel))

            # Maps / symbol maps / IPS / cgroups
            if ("maps" in low and ext in (".txt", ".log", "")) and not low.endswith(
                ".json"
            ):
                maps_files.append((r, rel))
            if any(
                k in low for k in ("symmap", "symbol", "shared-cache", "shared_cache")
            ) and ext in (".json", ".map", ".syms", ".nm", ".txt"):
                symmap_files.append((r, rel))
            if ext == ".ips":
                ips_files.append((r, rel))

            if low.endswith(SKIP_BUILD_SUFFIXES) or ext in BINARY_EXTS:
                continue
            discovered.append((_file_priority(rel), r, rel, st))

    discovered.sort(key=lambda x: (x[0], x[1].label, x[2]))
    files_skipped = max(0, len(discovered) - MAX_SCAN_FILES)
    scan_list = discovered[:MAX_SCAN_FILES]
    budget.truncated |= files_skipped > 0

    # Phase 2: load maps and symbol maps first so fault stacks symbolize in one pass
    syms = SymbolTable()
    for r, rel in maps_files[:8]:
        syms.load_maps(r, rel)
    for r, rel in symmap_files[:8]:
        syms.load_symbol_map(r, rel)

    # Phase 3: load structured metadata (session.json, result.json, timeline.jsonl, agent-calls.jsonl)
    sess = dict(session) if isinstance(session, dict) else {}
    if not sess:
        s_doc = main_root.read_json("session.json")
        if isinstance(s_doc, dict):
            sess = s_doc
    trusted_files = set()
    controller = _runner_controller(main_root, controller_state)
    cgroup_record = None
    if controller:
        trusted_files.update(("controller/unit-cgroup.json", "controller/app.stderr"))
        cgroup_record = controller.read_json("unit-cgroup.json")

    timeline_end = None
    timeline_has_first_ui = False
    timeline_rel = None
    for r in roots:
        for cand in ("run/timeline.jsonl", "timeline.jsonl"):
            for ln, row in r.read_jsonl(cand):
                timeline_rel = r.display_rel(cand)
                ev = row.get("event")
                if ev in ("first-ui", "first_ui", "ui-ready"):
                    timeline_has_first_ui = True
                if ev == "end" or row.get("reason"):
                    timeline_end = (ln, row)
            if timeline_rel:
                break
        if timeline_rel:
            break

    last_call_timeout = None
    transcript_tree = None
    for ln, row in main_root.read_jsonl("agent-calls.jsonl"):
        res = _dict(row.get("result"))
        argv = _list(row.get("argv"))
        if res.get("ok") is False and res.get("error") == "timeout":
            last_call_timeout = (
                ln,
                argv[:1],
                scrub_str(res.get("message"), secrets, 180),
            )
        if (
            argv
            and argv[0] in ("ui-tree", "find", "tap-label", "look")
            and isinstance(res.get("nodes"), list)
        ):
            transcript_tree = (res, f"agent-calls.jsonl:{ln:d}")

    # Phase 4: scan cgroup files explicitly for oom_kill / pids.max
    anomalies = []
    total_anomalies = 0
    counts_by_kind = {
        "mach_xpc_miss": 0,
        "enosys_syscall": 0,
        "limit_hit": 0,
        "cgroup_oom": 0,
        "cgroup_pids_max": 0,
        "daemon_crash_loop": 0,
    }

    def add_anomaly(
        kind: str,
        file_rel: str,
        lineno: int,
        detail: object,
        *,
        process: str | None = None,
        code: object = None,
        service: str | None = None,
        syscall: Record | None = None,
        limit: Record | None = None,
        excerpt: object = None,
    ) -> None:
        nonlocal total_anomalies
        total_anomalies += 1
        counts_by_kind[kind] = counts_by_kind.get(kind, 0) + 1
        item = {
            "kind": kind,
            "file": file_rel,
            "line": lineno,
            "detail": scrub_str(detail, secrets, 180),
        }
        if process:
            item["process"] = scrub_str(process, secrets, 64)
        if code is not None:
            item["code"] = str(code)
        if service:
            item["service"] = scrub_str(service, secrets, 120)
        if syscall:
            item["syscall"] = syscall
        if limit:
            item["limit"] = limit
        if excerpt:
            item["excerpt"] = scrub_str(excerpt, secrets, EXCERPT_MAX)
        anomalies.append(item)
        if len(anomalies) > ANOMALY_CAP:
            del anomalies[:-ANOMALY_CAP]

    cgroup_oom_hits = []
    cgroup_pids_hits = []
    cgroup_files = _dict(_dict(_dict(cgroup_record).get("cgroup")).get("files"))
    for name, counter in (("memory.events", "oom_kill"), ("pids.events", "max")):
        raw = cgroup_files.get(name)
        if not isinstance(raw, str) or len(raw) > MAX_LINE_BYTES:
            continue
        for line in raw.splitlines():
            key, _, value = line.partition(" ")
            count = _parse_int(value)
            if key != counter or not count or count < 0:
                continue
            source = "controller/unit-cgroup.json"
            if name == "memory.events":
                cgroup_oom_hits.append((source, 1, key, count, line))
                add_anomaly(
                    "cgroup_oom",
                    source,
                    1,
                    f"cgroup memory.events {key}={count:d}",
                    code=key,
                    excerpt=line,
                )
            else:
                cgroup_pids_hits.append((source, 1, count, line))
                add_anomaly(
                    "cgroup_pids_max",
                    source,
                    1,
                    f"cgroup pids.events max={count:d}",
                    code="pids.max",
                    excerpt=line,
                )
            break

    # Phase 5: scan logs & traces for faults, aborts, signals, anomalies, daemon loops
    pid_tags = {}
    runner_pid_tags = {}
    native_faults = []
    aborts = []
    abort_reasons = []
    exit_events = []
    fatal_lines = []
    sigtrace_events = []
    trace_crashes = []  # LLDB / GDB / .crash / .ips
    limit_hits_actual = []
    daemon_reaps = collections.defaultdict(
        list
    )  # key -> [(disp, ln, status_dict, line)]
    daemon_spawns = collections.defaultdict(list)  # tag -> [(disp, ln, pid)]
    plan_timeouts = []
    server_death: Record | None = None
    files_scanned = 0

    # Parse .ips crash files first
    for r, rel in ips_files[:6]:
        raw = r.read_json_text(rel)
        if raw:
            try:
                parsed = _parse_ips_crash(
                    raw, r.display_rel(rel), syms, secrets, budget
                )
            except (ValueError, RecursionError) as exc:
                budget.artifact_error(r.display_rel(rel), str(exc))
                continue
            if parsed:
                trace_crashes.append(parsed)
                files_scanned += 1

    if controller:
        scan_list.insert(0, (0, controller, "app.stderr", None))
    for _, r, rel, _ in scan_list:
        if not budget.time_left():
            break
        low = os.path.basename(rel).lower()
        if low.endswith((".ips", ".json", ".jsonl")) or low in (
            "memory.events",
            "pids.events",
            "pids.current",
            "pids.max",
            "cgroup.events",
        ):
            continue
        lines = r.read_lines_bounded(rel)
        if not lines:
            continue
        files_scanned += 1
        disp = r.display_rel(rel)
        runner_written = r is controller
        proc_hint = _infer_proc_from_path(rel)

        cur_nf: Record | None = None
        pending_nf: dict[str, Record] = {}
        cur_sig: Record | None = None
        sig_section = None
        cur_lldb: Record | None = None
        cur_gdb: Record | None = None
        cur_crash: Record | None = None

        def flush_nf() -> None:
            nonlocal cur_nf
            if cur_nf:
                native_faults.append(cur_nf)
                cur_nf = None

        for ln, raw_line in lines:
            if not budget.time_left():
                break
            if runner_written:
                death = _RX["server_died"].match(raw_line)
                if death and death[4] == "False":
                    server_death = {
                        "pid": int(death[1]),
                        "exit_status": int(death[2]),
                        "exit_signal": death[3] if death[3] != "-" else None,
                        "line": ln,
                        "file": disp,
                    }
            if not (
                cur_sig or cur_lldb or cur_gdb or cur_crash
            ) and not _LINE_PREFILTER.search(raw_line):
                continue
            line = raw_line.rstrip()
            prefix, marker, stamp = line.rpartition("mono_us=")
            if marker and prefix and prefix[-1].isspace() and stamp.isdecimal():
                line = prefix.rstrip()
            if not line:
                continue

            # 1) frostline-limit-hit
            if "frostline-limit-hit " in line:
                at = line.index("frostline-limit-hit ")
                parsed_lim = (
                    _FRU.parse_limit_line(line[at:].encode("utf-8", "replace"))
                    if _FRU
                    else _parse_limit_fallback(line[at:])
                )
                if parsed_lim:
                    is_hit = parsed_lim.get("action") != "high-water"
                    if is_hit and runner_written:
                        limit_hits_actual.append((disp, ln, parsed_lim, line))
                    meta = (_FRU.LIMITS.get(parsed_lim["name"]) if _FRU else None) or (
                        parsed_lim.get("lane") or "runtime",
                        parsed_lim["name"],
                        None,
                    )
                    add_anomaly(
                        "limit_hit",
                        disp,
                        ln,
                        "{} {} ({}/{})".format(
                            parsed_lim["name"],
                            parsed_lim.get("action"),
                            parsed_lim.get("value"),
                            parsed_lim.get("limit"),
                        ),
                        process=parsed_lim.get("proc") or proc_hint,
                        code=parsed_lim["name"],
                        limit={
                            "name": parsed_lim["name"],
                            "value": parsed_lim.get("value"),
                            "limit": parsed_lim.get("limit"),
                            "action": parsed_lim.get("action"),
                            "count": parsed_lim.get("n", 1),
                            "hit": is_hit,
                            "owner": meta[0],
                            "what": meta[1],
                        },
                        excerpt=line,
                    )
                    continue

            # 2) Darling native-fault & abort hooks
            m = _RX["nf_addr"].search(line)
            if m:
                tid = m.group(1)
                tgt = (
                    cur_nf
                    if (cur_nf and cur_nf["tid"] == tid)
                    else pending_nf.setdefault(
                        tid,
                        {
                            "tid": tid,
                            "syms": {},
                            "sym_order": [],
                            "frames": [],
                            "file": disp,
                            "line": ln,
                            "excerpt": line,
                        },
                    )
                )
                tgt.update(
                    {
                        "pid": int(m.group(2)),
                        "signal": int(m.group(3)),
                        "code": int(m.group(4)),
                        "fault_addr": int(m.group(5), 16),
                        "exe": m.group(6) or tgt.get("exe"),
                    }
                )
                continue
            m = _RX["nf_symbol"].search(line)
            if m:
                tid = m.group(1)
                tgt = (
                    cur_nf
                    if (cur_nf and cur_nf["tid"] == tid)
                    else pending_nf.setdefault(
                        tid,
                        {
                            "tid": tid,
                            "syms": {},
                            "sym_order": [],
                            "frames": [],
                            "file": disp,
                            "line": ln,
                            "excerpt": line,
                        },
                    )
                )
                what = m.group(2)
                tgt["syms"][what] = {
                    "addr": int(m.group(3), 16),
                    "image": _basename_image(m.group(4)),
                    "offset": int(m.group(5), 16),
                }
                if what not in tgt["sym_order"]:
                    tgt["sym_order"].append(what)
                continue
            m = _RX["native_fault"].search(line)
            if m:
                flush_nf()
                tid = m.group(1)
                fault: Record = {
                    "tid": tid,
                    "signal": int(m.group(2)),
                    "code": int(m.group(3)),
                    "pc": int(m.group(4), 16),
                    "lr": int(m.group(5), 16),
                    "frames": [],
                    "syms": {},
                    "sym_order": [],
                    "file": disp,
                    "line": ln,
                    "proc": proc_hint,
                    "excerpt": line,
                }
                pend = pending_nf.pop(tid, None)
                if pend:
                    for k in ("pid", "exe", "fault_addr", "syms", "sym_order"):
                        if k in pend and pend[k]:
                            fault[k] = pend[k]
                cur_nf = fault
                continue
            m = _RX["nf_frame"].search(line)
            if m and cur_nf and m.group(1) == cur_nf["tid"]:
                cur_nf["frames"].append(int(m.group(3), 16))
                continue
            m = _RX["fl_abort"].search(line)
            if m:
                frames_s = [x for x in (m.group(3) or "").split(",") if x]
                aborts.append(
                    {
                        "pid": int(m.group(1)),
                        "caller": m.group(2),
                        "frames": frames_s,
                        "file": disp,
                        "line": ln,
                        "proc": proc_hint,
                        "excerpt": line,
                    }
                )
                continue
            m = _RX["abort_reason"].search(line)
            if m:
                ns = int(m.group(3))
                abort_reasons.append(
                    {
                        "kind": m.group(1),
                        "pid": int(m.group(2)) if m.group(2) else None,
                        "namespace": OS_REASON_NS.get(ns, str(ns)),
                        "code": m.group(4),
                        "reason": m.group(6).strip(),
                        "file": disp,
                        "line": ln,
                        "excerpt": line,
                    }
                )
                continue
            m = _RX["exit_trace"].search(line)
            if m:
                st = _decode_exit_trace_status(m.group(1))
                exit_events.append(
                    {
                        "who": proc_hint or "app",
                        "tid": m.group(2),
                        "pc": int(m.group(3), 16),
                        "status": st,
                        "file": disp,
                        "line": ln,
                        "excerpt": line,
                    }
                )
                continue

            # 3) DisplayHost / launcher lifecycle lines
            m = _RX["daemon_spawn"].search(line)
            if m and runner_written:
                tag, pid = m.group(1), m.group(2)
                pid_tags[pid] = runner_pid_tags[pid] = tag
                daemon_spawns[tag].append((disp, ln, pid))
                continue
            m = _RX["launched_child"].search(line)
            if m:
                pid_tags[m.group(1)] = "app"
                continue
            m = _RX["real_child"].search(line)
            if m:
                ws = _decode_wait_status(m.group(3))
                exit_events.append(
                    {
                        "who": "app",
                        "pid": int(m.group(1)),
                        "status": ws,
                        "file": disp,
                        "line": ln,
                        "excerpt": line,
                    }
                )
                continue
            m = _RX["stage_image"].search(line)
            if m:
                ws = _decode_wait_status(m.group(3))
                exit_events.append(
                    {
                        "who": "DisplayHost",
                        "pid": int(m.group(1)),
                        "status": ws,
                        "file": disp,
                        "line": ln,
                        "excerpt": line,
                    }
                )
                continue
            m = _RX["daemon_reaped"].search(line)
            if m and runner_written:
                idx_s, tag, waited, st_hex = (
                    m.group(1),
                    m.group(2),
                    m.group(3),
                    m.group(4),
                )
                ws = _decode_wait_status(st_hex)
                dname = tag or runner_pid_tags.get(waited) or (f"daemon#{idx_s}")
                daemon_reaps[dname].append((disp, ln, ws, line))
                continue
            m = _RX["ld_fatal"].search(line)
            if m:
                fatal_lines.append(
                    {
                        "who": "DisplayHost",
                        "reason": f"DisplayHost fatal: {m.group(1)}",
                        "file": disp,
                        "line": ln,
                        "excerpt": line,
                        "layer": "daemon",
                    }
                )
                continue

            # 4) Mach / XPC lookup misses (1102 / bootstrap-reply / NSCocoaErrorDomain / mach-msg-error)
            if "bootstrap-reply" in line:
                fields = _bootstrap_reply_fields(line)
                err = _parse_int(fields.get("error"))
                rc = _parse_int(fields.get("rc"))
                if err is not None and (err != 0 or rc not in (None, 0)):
                    svc = fields["service"]
                    add_anomaly(
                        "mach_xpc_miss",
                        disp,
                        ln,
                        f"bootstrap lookup failed for {svc} (error={err:d})",
                        process=pid_tags.get(fields.get("sender")) or proc_hint,
                        code=str(err),
                        service=svc,
                        excerpt=line,
                    )
                continue
            if _RX["xpc_bad"].search(line):
                m = _RX["xpc_1102_a"].search(line) or _RX["xpc_1102_b"].search(line)
                if m:
                    svc = m.group(1)
                    code = "1102" if re.search(r"\b1102\b", line) else "lookup-failed"
                    add_anomaly(
                        "mach_xpc_miss",
                        disp,
                        ln,
                        f"Mach/XPC lookup miss for {svc} ({code})",
                        process=proc_hint,
                        code=code,
                        service=svc,
                        excerpt=line,
                    )
                    continue
            m = _RX["checkin_fail"].search(line)
            if m:
                add_anomaly(
                    "mach_xpc_miss",
                    disp,
                    ln,
                    f"bootstrap_check_in failed for {m.group(1)}",
                    process=proc_hint,
                    code="checkin-failed",
                    service=m.group(1),
                    excerpt=line,
                )
                continue
            m = _RX["xpc_cocoa"].search(line)
            if m:
                add_anomaly(
                    "mach_xpc_miss",
                    disp,
                    ln,
                    f"XPC connection error NSCocoaErrorDomain Code={m.group(1)}",
                    process=proc_hint,
                    code=m.group(1),
                    service=m.group(2),
                    excerpt=line,
                )
                continue
            m = _RX["ds_mach_err"].search(line)
            if m:
                add_anomaly(
                    "mach_xpc_miss",
                    disp,
                    ln,
                    f"darlingserver mach_msg {m.group(1)} error mr={m.group(2)} msgh_id={m.group(3)}",
                    process=pid_tags.get(m.group(5)) or "darlingserver",
                    code=m.group(2),
                    excerpt=line,
                )
                continue

            # 5) Unimplemented syscalls / ENOSYS
            m = _RX["unimpl_sys"].search(line)
            if m:
                nr = int(m.group(1))
                sname = _syscall_name(nr)
                add_anomaly(
                    "enosys_syscall",
                    disp,
                    ln,
                    f"Unimplemented BSD syscall {nr:d} ({sname}) -> ENOSYS",
                    process=proc_hint,
                    code="ENOSYS",
                    syscall={"number": nr, "name": sname},
                    excerpt=line,
                )
                continue
            m = _RX["unimpl_trap"].search(line)
            if m:
                nr = int(m.group(1))
                add_anomaly(
                    "enosys_syscall",
                    disp,
                    ln,
                    f"Unimplemented machdep trap {nr:d} -> ENOSYS",
                    process=proc_hint,
                    code="ENOSYS",
                    syscall={"number": nr, "name": f"machdep_trap_{nr:d}"},
                    excerpt=line,
                )
                continue
            m = _RX["unk_sys"].search(line)
            if m:
                nr = int(m.group(2))
                sname = (
                    _syscall_name(nr)
                    if m.group(1) == "syscall"
                    else f"machdep_trap_{nr:d}"
                )
                add_anomaly(
                    "enosys_syscall",
                    disp,
                    ln,
                    f"Unknown {m.group(1)} {nr:d} ({sname}) -> ENOSYS",
                    process=proc_hint,
                    code="ENOSYS",
                    syscall={"number": nr, "name": sname},
                    excerpt=line,
                )
                continue
            if _RX["enosys"].search(line):
                add_anomaly(
                    "enosys_syscall",
                    disp,
                    ln,
                    "ENOSYS / Function not implemented",
                    process=proc_hint,
                    code="ENOSYS",
                    excerpt=line,
                )
                continue

            # 7) Plan / input timeout lines
            if _RX["plan_timeout"].search(line):
                plan_timeouts.append((disp, ln, line))

            # 8) sigtrace.txt events
            ms1 = _RX["sigtrace_hdr"].match(line)
            ms2 = None if ms1 else _RX["sigtrace_l3"].match(line)
            if ms1 or ms2:
                if cur_sig:
                    sigtrace_events.append(cur_sig)
                if ms1:
                    cur_sig = {
                        "sig": int(ms1.group(1)),
                        "sender_pid": int(ms1.group(3)),
                        "sender": ms1.group(4),
                        "target_pid": int(ms1.group(5)),
                        "target": ms1.group(6),
                        "code": int(ms1.group(7)),
                        "ustack": [],
                        "file": disp,
                        "line": ln,
                        "excerpt": line,
                    }
                else:
                    assert ms2 is not None
                    cur_sig = {
                        "sig": int(ms2.group(1)),
                        "target_pid": int(ms2.group(2)),
                        "sender_pid": int(ms2.group(3)),
                        "sender": ms2.group(4),
                        "code": int(ms2.group(5)),
                        "target": ms2.group(6),
                        "ustack": [],
                        "file": disp,
                        "line": ln,
                        "excerpt": line,
                    }
                sig_section = None
                continue
            if cur_sig:
                s_strip = line.strip()
                if s_strip in ("ustack:", "USTACK"):
                    sig_section = "ustack"
                    continue
                if s_strip in ("kstack:", "KSTACK", "END") or s_strip.startswith("#"):
                    sig_section = None
                    continue
                if sig_section == "ustack" and s_strip:
                    cur_sig["ustack"].append(s_strip)
                    continue

            # 9) LLDB / GDB / .crash text traces
            mlt = _RX["lldb_thread"].match(line)
            if mlt:
                stop = mlt.group(4) or ""
                sig_m = re.search(r"\b(SIG[A-Z0-9]+)\b", stop)
                sig_name = (
                    sig_m.group(1)
                    if sig_m
                    else (
                        "SIGSEGV"
                        if "EXC_BAD_ACCESS" in stop
                        else ("SIGTRAP" if "EXC_BREAKPOINT" in stop else None)
                    )
                )
                cur_lldb = {
                    "kind": "abort" if sig_name == "SIGABRT" else "crash",
                    "signal": {
                        "number": SIG_BY_NAME.get(sig_name),
                        "name": sig_name,
                        "code": None,
                    }
                    if sig_name
                    else None,
                    "fault_address": None,
                    "abort_reason": stop.strip() or None,
                    "process": {
                        "name": proc_hint or "app",
                        "pid": None,
                        "role": "daemon" if _is_daemon_name(proc_hint) else "app",
                    },
                    "thread": {
                        "tid": _parse_int(mlt.group(2)),
                        "name": mlt.group(3),
                        "index": int(mlt.group(1)),
                    },
                    "frames": [],
                    "file": disp,
                    "line": ln,
                    "excerpt": line,
                }
                trace_crashes.append(cur_lldb)
                continue
            mlf = _RX["lldb_frame"].match(line)
            if mlf:
                if cur_lldb is None:
                    cur_lldb = {
                        "kind": "crash",
                        "signal": None,
                        "fault_address": None,
                        "abort_reason": None,
                        "process": {
                            "name": proc_hint or "app",
                            "pid": None,
                            "role": "app",
                        },
                        "thread": None,
                        "frames": [],
                        "file": disp,
                        "line": ln,
                        "excerpt": line,
                    }
                    trace_crashes.append(cur_lldb)
                if len(cur_lldb["frames"]) < STACK_CAP:
                    cur_lldb["frames"].append(
                        {
                            "index": int(mlf.group(1)),
                            "address": mlf.group(2),
                            "image": _basename_image(mlf.group(3)),
                            "offset": (f"0x{int(mlf.group(5)):x}")
                            if mlf.group(5)
                            else None,
                            "symbol": mlf.group(4).strip(),
                            "symbolized_by": "lldb",
                            "source": f"{disp}:{ln:d}",
                        }
                    )
                continue
            mg = _RX["gdb_sig"].search(line)
            if mg:
                sig_name = mg.group(1)
                cur_gdb = {
                    "kind": "abort" if sig_name == "SIGABRT" else "crash",
                    "signal": {
                        "number": SIG_BY_NAME.get(sig_name),
                        "name": sig_name,
                        "code": None,
                    },
                    "fault_address": None,
                    "abort_reason": (mg.group(2) or "").strip() or None,
                    "process": {
                        "name": proc_hint or "app",
                        "pid": None,
                        "role": "daemon" if _is_daemon_name(proc_hint) else "app",
                    },
                    "thread": None,
                    "frames": [],
                    "file": disp,
                    "line": ln,
                    "excerpt": line,
                }
                trace_crashes.append(cur_gdb)
                continue
            mgf = _RX["gdb_frame"].match(line)
            if mgf and (
                cur_gdb is not None or low.endswith((".gdb", ".bt", ".stacks"))
            ):
                if cur_gdb is None:
                    cur_gdb = {
                        "kind": "crash",
                        "signal": None,
                        "fault_address": None,
                        "abort_reason": None,
                        "process": {
                            "name": proc_hint or "app",
                            "pid": None,
                            "role": "app",
                        },
                        "thread": None,
                        "frames": [],
                        "file": disp,
                        "line": ln,
                        "excerpt": line,
                    }
                    trace_crashes.append(cur_gdb)
                if len(cur_gdb["frames"]) < STACK_CAP:
                    cur_gdb["frames"].append(
                        {
                            "index": int(mgf.group(1)),
                            "address": mgf.group(2),
                            "image": _basename_image(mgf.group(4) or mgf.group(5)),
                            "offset": None,
                            "symbol": mgf.group(3),
                            "symbolized_by": "gdb",
                            "source": f"{disp}:{ln:d}",
                        }
                    )
                continue
            mcp = _RX["crash_proc"].match(line)
            if mcp:
                cur_crash = {
                    "kind": "crash",
                    "signal": None,
                    "fault_address": None,
                    "abort_reason": None,
                    "process": {
                        "name": mcp.group(1).strip(),
                        "pid": int(mcp.group(2)),
                        "role": "app",
                    },
                    "thread": None,
                    "frames": [],
                    "file": disp,
                    "line": ln,
                    "excerpt": line,
                }
                trace_crashes.append(cur_crash)
                continue
            if cur_crash:
                mce = _RX["crash_exc"].match(line)
                if mce:
                    sig_name = mce.group(2)
                    cur_crash["abort_reason"] = mce.group(1)
                    if sig_name:
                        cur_crash["signal"] = {
                            "number": SIG_BY_NAME.get(sig_name),
                            "name": sig_name,
                            "code": None,
                        }
                        if sig_name == "SIGABRT":
                            cur_crash["kind"] = "abort"
                    continue
                mct = _RX["crash_thread"].match(line)
                if mct:
                    cur_crash["thread"] = {
                        "tid": None,
                        "name": None,
                        "index": int(mct.group(1)),
                    }
                    continue
                mcf = _RX["crash_frame"].match(line)
                if mcf and len(cur_crash["frames"]) < STACK_CAP:
                    cur_crash["frames"].append(
                        {
                            "index": int(mcf.group(1)),
                            "address": mcf.group(3),
                            "image": _basename_image(mcf.group(2)),
                            "offset": None,
                            "symbol": scrub_str(mcf.group(4).strip(), secrets, 160),
                            "symbolized_by": "crash-log",
                            "source": f"{disp}:{ln:d}",
                        }
                    )
                    continue

            # 10) Fatal / exception text lines
            mf = _RX["fatal_text"].search(line)
            if mf:
                fatal_lines.append(
                    {
                        "who": proc_hint or "app",
                        "reason": scrub_str(line, secrets, 200),
                        "file": disp,
                        "line": ln,
                        "excerpt": scrub_str(line, secrets, EXCERPT_MAX),
                        "layer": None,
                    }
                )
                continue
            mjf = _RX["js_fatal"].search(line)
            if mjf:
                fatal_lines.append(
                    {
                        "who": "app",
                        "reason": scrub_str(
                            mjf.group(1) or mjf.group(2) or line, secrets, 200
                        ),
                        "file": disp,
                        "line": ln,
                        "excerpt": scrub_str(line, secrets, EXCERPT_MAX),
                        "layer": "app",
                    }
                )

        flush_nf()
        for pend in pending_nf.values():
            if pend.get("syms") or pend.get("fault_addr") is not None:
                native_faults.append(pend)
        if cur_sig:
            sigtrace_events.append(cur_sig)

    # Emit daemon_crash_loop anomalies for daemons reaped repeatedly or killed by fatal signals
    daemon_crash_loops = []
    for dname, reaps in sorted(daemon_reaps.items()):
        if len(reaps) >= 2:
            last_disp, last_ln, last_ws, last_line = reaps[-1]
            sig_s = last_ws.get("signame") or (
                "exit {}".format(last_ws.get("exit_code"))
            )
            detail = f"daemon {dname} crash-looped ({len(reaps):d} exits, last {sig_s})"
            daemon_crash_loops.append(
                (dname, len(reaps), last_disp, last_ln, last_ws, last_line)
            )
            add_anomaly(
                "daemon_crash_loop",
                last_disp,
                last_ln,
                detail,
                process=dname,
                code=sig_s,
                excerpt=last_line,
            )
    for tag, spawns in sorted(daemon_spawns.items()):
        if len(spawns) >= 3 and tag not in daemon_reaps:
            last_disp, last_ln, pid = spawns[-1]
            detail = f"daemon {tag} respawned {len(spawns):d} times (last pid={pid})"
            daemon_crash_loops.append(
                (tag, len(spawns), last_disp, last_ln, {}, detail)
            )
            add_anomaly(
                "daemon_crash_loop",
                last_disp,
                last_ln,
                detail,
                process=tag,
                code="respawn-loop",
                excerpt=detail,
            )

    if server_death:
        how = server_death.get("exit_signal") or (
            "exit {}".format(server_death["exit_status"])
        )
        add_anomaly(
            "daemon_crash_loop",
            server_death["file"],
            server_death["line"],
            f"darlingserver died ({how})",
            process="darlingserver",
            code=how,
        )

    # Phase 6: synthesize unified death/fault verdict + stack frames + suspected layer + hints
    verdict, hints = _build_verdict_and_hints(
        syms=syms,
        pid_tags=pid_tags,
        sess=sess,
        server_death=server_death,
        native_faults=native_faults,
        aborts=aborts,
        abort_reasons=abort_reasons,
        trace_crashes=trace_crashes,
        exit_events=exit_events,
        fatal_lines=fatal_lines,
        sigtrace_events=sigtrace_events,
        cgroup_oom_hits=cgroup_oom_hits,
        cgroup_pids_hits=cgroup_pids_hits,
        limit_hits_actual=limit_hits_actual,
        daemon_crash_loops=daemon_crash_loops,
        timeline_end=timeline_end,
        timeline_has_first_ui=timeline_has_first_ui,
        timeline_rel=timeline_rel,
        last_call_timeout=last_call_timeout,
        plan_timeouts=plan_timeouts,
        anomalies=anomalies,
        counts_by_kind=counts_by_kind,
        secrets=secrets,
        trusted_files=trusted_files,
    )

    # Phase 7: UI state at death (newest AX/UI tree + last 3 frames)
    ui_state = {
        "available": False,
        "tree_source": None,
        "focused_element": None,
        "visible_alerts": [],
        "top_level_views": [],
        "node_count": 0,
        "frames": [],
    }
    tree_candidates.sort(key=lambda x: (x[0], x[2]), reverse=True)
    for _, tr_root, tr_rel in tree_candidates[:MAX_SCAN_FILES]:
        if not budget.time_left():
            break
        tree_obj = tr_root.read_json(tr_rel)
        if isinstance(tree_obj, (dict, list)):
            ui_state.update(
                _summarize_ui_tree(
                    tree_obj, tr_root.display_rel(tr_rel), secrets, budget
                )
            )
            break
    else:
        if transcript_tree is not None:
            ui_state.update(
                _summarize_ui_tree(
                    transcript_tree[0], transcript_tree[1], secrets, budget
                )
            )

    frame_candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
    ui_state["frames"] = [
        {
            "path": p,
            "kind": kind,
            "timestamp_utc": _iso(mtime),
            "mtime": round(mtime, 3),
            "bytes": sz,
        }
        for mtime, p, kind, sz in frame_candidates[:FRAMES_CAP]
    ]

    app_meta = _dict(sess.get("app"))
    src_name = os.path.basename(str(app_meta.get("source") or "").rstrip("/"))
    app_out = (
        {
            "name": src_name[:-4]
            if src_name.endswith(".app")
            else (app_meta.get("display") or None),
            "bundle_id": app_meta.get("bundle_id"),
            "version": app_meta.get("version"),
        }
        if app_meta
        else None
    )

    budget.time_left()
    if budget.truncated and verdict["kind"] == "ok":
        hints.update(
            confidence="low",
            rationale="No fatal evidence was found in the portion of the run that was scanned.",
        )
    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
    run_state = _map_run_state(verdict["kind"], sess)
    next_cmd = (
        hints["next_actions"][0]["command"]
        if hints.get("next_actions") and hints["next_actions"][0].get("command")
        else f"frostline logs --run {main_root.raw.name} --native --tail 40"
    )

    out = {
        "ok": True,
        "cmd": "autopsy",
        "schema_version": SCHEMA_VERSION,
        "run": {
            "name": main_root.raw.name,
            "path": str(main_root.raw),
            "device": device or sess.get("device"),
            "state": run_state,
            "app": app_out,
            "elapsed_ms": elapsed_ms,
        },
        "verdict": verdict,
        "anomalies": {
            "total_seen": total_anomalies,
            "returned": len(anomalies),
            "cap": ANOMALY_CAP,
            "counts_by_kind": counts_by_kind,
            "items": anomalies,
        },
        "ui_state": ui_state,
        "hints": hints,
        "artifacts": {
            "files_scanned": files_scanned,
            "files_skipped": files_skipped,
            "refused_symlinks": refused_symlinks[:REFUSED_SYMLINKS_CAP],
            "notes": notes[:NOTES_CAP],
            "truncated_lines": budget.truncated_lines,
        },
        "redacted": True,
        "artifact_errors": {
            scrub_str(path, secrets): reason for path, reason in budget.errors.items()
        },
        "truncated": budget.truncated or not budget.time_left(),
        "next": next_cmd,
    }

    cleaned = _scrub_recursive(out, secrets)
    assert isinstance(cleaned, dict)
    return _enforce_output_budget(cleaned)


def _infer_proc_from_path(rel: str) -> str | None:
    base = os.path.basename(rel).lower()
    if base.startswith("server") or "darlingserver" in base:
        return "darlingserver"
    if base.endswith(".stderr") and base not in (
        "stderr.log",
        "app.stderr",
        "launch.stderr",
    ):
        return base[: -len(".stderr")]
    if "displayhost" in base:
        return "DisplayHost"
    return None


def _parse_limit_fallback(text: str) -> Record | None:
    fields = dict(re.findall(r"([a-z_]+)=(\S+)", text[:600]))
    name = fields.get("name")
    if not name or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", name):
        return None
    return {
        "name": name,
        "lane": (fields.get("lane") or "")[:16],
        "pid": _parse_int(fields.get("pid")),
        "proc": (fields.get("proc") or "")[:64],
        "value": _parse_int(fields.get("value")),
        "limit": _parse_int(fields.get("limit")),
        "action": (fields.get("action") or "hit")[:24],
        "n": _parse_int(fields.get("n")) or 1,
        "t_us": _parse_int(fields.get("t_us")),
    }


def _symbolize_native_fault(nf: Record, syms: SymbolTable) -> list[Record]:
    frames = []
    idx = 0
    if nf.get("syms"):
        for what in nf.get("sym_order") or sorted(nf["syms"]):
            sy = nf["syms"][what]
            img = sy.get("image")
            off = sy.get("offset")
            real = img not in (None, "anon", "unmapped", "-", "?")
            sym, how = syms.lookup_image_offset(img, off) if real else (None, None)
            frames.append(
                {
                    "index": idx,
                    "address": "0x{:x}".format(sy["addr"]),
                    "image": img if real else None,
                    "offset": (f"0x{off:x}") if real and off is not None else None,
                    "symbol": sym,
                    "symbolized_by": how or ("native-fault-symbol" if real else "raw"),
                    "source": "{}:{:d}".format(nf["file"], nf["line"]),
                }
            )
            idx += 1
    else:
        for addr in [nf.get("pc"), nf.get("lr")] if nf.get("pc") is not None else []:
            if addr is None:
                continue
            fr = syms.symbolize_addr(addr)
            fr.update(
                {"index": idx, "source": "{}:{:d}".format(nf["file"], nf["line"])}
            )
            frames.append(fr)
            idx += 1
    for addr in (nf.get("frames") or [])[: max(0, STACK_CAP - len(frames))]:
        fr = syms.symbolize_addr(addr)
        fr.update({"index": idx, "source": "{}:{:d}".format(nf["file"], nf["line"])})
        frames.append(fr)
        idx += 1
    return frames[:STACK_CAP]


def _symbolize_abort(ab: Record, syms: SymbolTable) -> list[Record]:
    frames = []
    raw_sites = [ab["caller"]] + [
        x for x in ab.get("frames") or [] if x != ab["caller"]
    ]
    for i, site in enumerate(raw_sites[:STACK_CAP]):
        m = re.match(r"^([^+]+)\+0x([0-9a-fA-F]+)$", site)
        if m:
            img, off = _basename_image(m.group(1)), int(m.group(2), 16)
            sym, how = syms.lookup_image_offset(img, off)
            frames.append(
                {
                    "index": i,
                    "address": None,
                    "image": img,
                    "offset": f"0x{off:x}",
                    "symbol": sym,
                    "symbolized_by": how or "native-fault-symbol",
                    "source": "{}:{:d}".format(ab["file"], ab["line"]),
                }
            )
        else:
            addr = _parse_int(site)
            if addr is not None:
                fr = syms.symbolize_addr(addr)
                fr.update(
                    {"index": i, "source": "{}:{:d}".format(ab["file"], ab["line"])}
                )
                frames.append(fr)
            else:
                frames.append(
                    {
                        "index": i,
                        "address": None,
                        "image": None,
                        "offset": None,
                        "symbol": site[:160],
                        "symbolized_by": "raw",
                        "source": "{}:{:d}".format(ab["file"], ab["line"]),
                    }
                )
    return frames


def _build_verdict_and_hints(
    *,
    syms: SymbolTable,
    pid_tags: dict[str, str],
    sess: Record,
    server_death: Record | None,
    native_faults: list[Record],
    aborts: list[Record],
    abort_reasons: list[Record],
    trace_crashes: list[Record],
    exit_events: list[Record],
    fatal_lines: list[Record],
    sigtrace_events: list[Record],
    cgroup_oom_hits: list[tuple[str, int, str, int, str]],
    cgroup_pids_hits: list[tuple[str, int, int, str]],
    limit_hits_actual: list[tuple[str, int, Record, str]],
    daemon_crash_loops: list[tuple[str, int, str, int, Record, str]],
    timeline_end: tuple[int, Record] | None,
    timeline_has_first_ui: bool,
    timeline_rel: str | None,
    last_call_timeout: tuple[int, list[Any], str | None] | None,
    plan_timeouts: list[tuple[str, int, str]],
    anomalies: list[Record],
    counts_by_kind: dict[str, int],
    secrets: Iterable[str | bytes],
    trusted_files: set[str],
) -> tuple[Record, Record]:
    evidence = []

    def cite(file_rel: str, line: int, excerpt: object) -> None:
        ref = {
            "file": file_rel,
            "line": line,
            "excerpt": scrub_str(excerpt, secrets, EXCERPT_MAX),
        }
        if len(evidence) < EVIDENCE_CAP and ref not in evidence:
            evidence.append(ref)

    verdict = {
        "kind": "unknown",
        "severity": "unknown",
        "summary": "No crash, abort, hang, or limit failure detected in available run artifacts.",
        "signal": None,
        "exit_code": None,
        "fault_address": None,
        "abort_reason": None,
        "faulting_process": None,
        "faulting_thread": None,
        "signature": None,
        "stack_frames": [],
        "evidence": evidence,
    }

    # Attach latest abort reason if present
    abort_reason_text = None
    if abort_reasons:
        ar = abort_reasons[-1]
        abort_reason_text = (
            "{} ({}): {}".format(ar["namespace"], ar["code"], ar["reason"])
            if ar["reason"]
            else "{} ({})".format(ar["namespace"], ar["code"])
        )
        cite(ar["file"], ar["line"], ar["excerpt"])

    # Watchdog SI_TIMER check in sigtrace
    watchdog_sig = next(
        (s for s in sigtrace_events if s["sig"] == 9 and s["code"] == -2), None
    )

    # Priority 1: OOM kill (cgroup oom_kill / MemoryMax)
    if cgroup_oom_hits:
        disp, ln, kind_s, count_n, ex = cgroup_oom_hits[0]
        cite(disp, ln, ex)
        verdict.update(
            {
                "kind": "oom",
                "severity": "fatal",
                "summary": f"A process was killed by cgroup OOM ({kind_s}={count_n:d} at {disp}:{ln:d}).",
                "signal": {"number": 9, "name": "SIGKILL", "code": None},
                "exit_code": 137,
            }
        )

    # Priority 2: Darling native fault (with symbolized frames)
    elif native_faults:
        nf = native_faults[0]
        frames = _symbolize_native_fault(nf, syms)
        sig_num = nf.get("signal")
        sig_name = SIGNALS.get(sig_num, f"SIG{sig_num:d}") if sig_num else None
        proc_name = (
            nf.get("exe")
            or pid_tags.get(str(nf.get("pid") or ""))
            or pid_tags.get(str(nf.get("tid") or ""))
            or nf.get("proc")
            or "app"
        )
        role = "daemon" if _is_daemon_name(proc_name) else "app"
        sig_id = _match_signature(frames, [abort_reason_text, nf.get("excerpt")])
        cite(nf["file"], nf["line"], nf["excerpt"])
        top_desc = _top_frame_label(frames)
        verdict.update(
            {
                "kind": "abort" if sig_num == 6 else "crash",
                "severity": "fatal",
                "summary": "{} crashed with {}{}.".format(
                    proc_name,
                    sig_name or "signal",
                    " at " + top_desc if top_desc else "",
                ),
                "signal": {"number": sig_num, "name": sig_name, "code": nf.get("code")}
                if sig_num
                else None,
                "exit_code": (128 + sig_num) if sig_num else None,
                "fault_address": ("0x{:x}".format(nf["fault_addr"]))
                if nf.get("fault_addr") is not None
                else None,
                "abort_reason": abort_reason_text,
                "faulting_process": {
                    "name": proc_name,
                    "pid": nf.get("pid"),
                    "role": role,
                },
                "faulting_thread": {
                    "tid": _parse_int(nf.get("tid")),
                    "name": None,
                    "index": None,
                },
                "signature": sig_id,
                "stack_frames": frames,
            }
        )

    # Priority 3: frostline-abort
    elif aborts:
        ab = aborts[0]
        frames = _symbolize_abort(ab, syms)
        proc_name = pid_tags.get(str(ab["pid"]), ab.get("proc") or "app")
        role = "daemon" if _is_daemon_name(proc_name) else "app"
        sig_id = _match_signature(frames, [abort_reason_text, ab.get("excerpt")])
        cite(ab["file"], ab["line"], ab["excerpt"])
        top_desc = _top_frame_label(frames)
        verdict.update(
            {
                "kind": "abort",
                "severity": "fatal",
                "summary": "{} aborted (SIGABRT){}.".format(
                    proc_name, " in " + top_desc if top_desc else ""
                ),
                "signal": {"number": 6, "name": "SIGABRT", "code": None},
                "exit_code": 134,
                "abort_reason": abort_reason_text,
                "faulting_process": {"name": proc_name, "pid": ab["pid"], "role": role},
                "signature": sig_id,
                "stack_frames": frames,
            }
        )

    # Priority 4: .ips / .crash / LLDB / GDB crash trace
    elif trace_crashes:
        tc = trace_crashes[0]
        frames = tc.get("frames") or []
        sig_id = _match_signature(frames, [tc.get("abort_reason"), abort_reason_text])
        cite(tc["file"], tc["line"], tc["excerpt"])
        sig_obj = tc.get("signal")
        proc_obj = tc.get("process") or {"name": "app", "pid": None, "role": "app"}
        top_desc = _top_frame_label(frames)
        verdict.update(
            {
                "kind": tc.get("kind", "crash"),
                "severity": "fatal",
                "summary": "{} {}{}{}.".format(
                    proc_obj.get("name") or "app",
                    "aborted" if tc.get("kind") == "abort" else "crashed",
                    " with {}".format(sig_obj["name"])
                    if sig_obj and sig_obj.get("name")
                    else "",
                    " at " + top_desc if top_desc else "",
                ),
                "signal": sig_obj,
                "exit_code": (128 + sig_obj["number"])
                if (sig_obj and sig_obj.get("number"))
                else None,
                "fault_address": tc.get("fault_address"),
                "abort_reason": tc.get("abort_reason") or abort_reason_text,
                "faulting_process": proc_obj,
                "faulting_thread": tc.get("thread"),
                "signature": sig_id,
                "stack_frames": frames[:STACK_CAP],
            }
        )

    # Priority 5: darlingserver death or daemon crash-loop
    elif isinstance(server_death, dict):
        how = server_death.get("exit_signal") or (
            "exit {}".format(server_death.get("exit_status"))
        )
        sig_num = SIG_BY_NAME.get(str(server_death.get("exit_signal") or "").upper())
        cite(server_death["file"], server_death["line"], f"darlingserver died ({how})")
        verdict.update(
            {
                "kind": "daemon-crash-loop",
                "severity": "fatal",
                "summary": f"darlingserver died ({how}) during the run.",
                "signal": {
                    "number": sig_num,
                    "name": server_death.get("exit_signal"),
                    "code": None,
                }
                if server_death.get("exit_signal")
                else None,
                "exit_code": server_death.get("exit_status"),
                "faulting_process": {
                    "name": "darlingserver",
                    "pid": server_death.get("pid"),
                    "role": "darlingserver",
                },
            }
        )
    elif daemon_crash_loops:
        dname, cnt, disp, ln, ws, ex = daemon_crash_loops[0]
        cite(disp, ln, ex)
        verdict.update(
            {
                "kind": "daemon-crash-loop",
                "severity": "fatal",
                "summary": f"Daemon {dname} entered a crash-loop ({cnt:d} exits).",
                "signal": {"number": ws["signal"], "name": ws["signame"], "code": None}
                if ws.get("signal")
                else None,
                "exit_code": ws.get("exit_code"),
                "faulting_process": {"name": dname, "pid": None, "role": "daemon"},
            }
        )

    # Priority 6: Watchdog SIGKILL (SI_TIMER)
    elif watchdog_sig:
        cite(watchdog_sig["file"], watchdog_sig["line"], watchdog_sig["excerpt"])
        verdict.update(
            {
                "kind": "hang",
                "severity": "fatal",
                "summary": "Render watchdog SIGKILL (SI_TIMER) terminated {}.".format(
                    watchdog_sig["target"]
                ),
                "signal": {"number": 9, "name": "SIGKILL", "code": -2},
                "exit_code": 137,
                "faulting_process": {
                    "name": watchdog_sig["target"],
                    "pid": watchdog_sig["target_pid"],
                    "role": "daemon"
                    if _is_daemon_name(watchdog_sig["target"])
                    else "app",
                },
                "signature": "render-watchdog",
            }
        )

    # Priority 7: cgroup pids.max / Frostline hard limit hit
    elif cgroup_pids_hits or limit_hits_actual:
        if cgroup_pids_hits:
            disp, ln, _, ex = cgroup_pids_hits[0]
            cite(disp, ln, ex)
            verdict.update(
                {
                    "kind": "resource-limit",
                    "severity": "fatal",
                    "summary": f"Run hit cgroup pids.max / task budget limit ({disp}:{ln:d}).",
                    "faulting_process": {
                        "name": "device-cgroup",
                        "pid": None,
                        "role": "daemon",
                    },
                }
            )
        else:
            disp, ln, lim, ex = limit_hits_actual[0]
            cite(disp, ln, ex)
            verdict.update(
                {
                    "kind": "resource-limit",
                    "severity": "error",
                    "summary": "Run hit Frostline limit {} ({}/{}, action={}) in {}.".format(
                        lim["name"],
                        lim.get("value"),
                        lim.get("limit"),
                        lim.get("action"),
                        lim.get("proc") or "runtime",
                    ),
                    "faulting_process": {
                        "name": lim.get("proc") or "runtime",
                        "pid": lim.get("pid"),
                        "role": "daemon" if _is_daemon_name(lim.get("proc")) else "app",
                    },
                }
            )

    # Priority 8: Signal/non-zero process exit from waitpid / session.app_exit / fatal text
    elif any(
        e["status"].get("signal") or (e["status"].get("exit_code") not in (None, 0))
        for e in exit_events
    ):
        bad = next(
            e
            for e in exit_events
            if e["status"].get("signal")
            or (e["status"].get("exit_code") not in (None, 0))
        )
        ws = bad["status"]
        cite(bad["file"], bad["line"], bad["excerpt"])
        sig_num = ws.get("signal")
        sig_name = ws.get("signame")
        frames = (
            [
                dict(
                    syms.symbolize_addr(bad["pc"]),
                    index=0,
                    source="{}:{:d}".format(bad["file"], bad["line"]),
                )
            ]
            if bad.get("pc")
            else []
        )
        verdict.update(
            {
                "kind": "abort"
                if sig_num == 6
                else ("crash" if sig_num else "exit-nonzero"),
                "severity": "fatal",
                "summary": "{} exited with {}.".format(
                    bad["who"], sig_name or "exit code {}".format(ws.get("exit_code"))
                ),
                "signal": {"number": sig_num, "name": sig_name, "code": None}
                if sig_num
                else None,
                "exit_code": ws.get("exit_code")
                if ws.get("exit_code") is not None
                else ((128 + sig_num) if sig_num else None),
                "abort_reason": abort_reason_text,
                "faulting_process": {
                    "name": bad["who"],
                    "pid": bad.get("pid"),
                    "role": "daemon" if _is_daemon_name(bad["who"]) else "app",
                },
                "stack_frames": frames,
            }
        )

    elif isinstance(sess.get("app_exit"), dict) and (
        sess["app_exit"].get("exit_signal")
        or sess["app_exit"].get("exit_status") not in (None, 0)
    ):
        ae = sess["app_exit"]
        sig_name = ae.get("exit_signal")
        sig_num = SIG_BY_NAME.get(str(sig_name or "").upper())
        cite("session.json", 1, f"app_exit={json.dumps(ae)}")
        verdict.update(
            {
                "kind": "abort"
                if sig_num == 6
                else ("crash" if sig_name else "exit-nonzero"),
                "severity": "fatal",
                "summary": "App (pid {}) exited with {}.".format(
                    ae.get("pid"), sig_name or "status {}".format(ae.get("exit_status"))
                ),
                "signal": {"number": sig_num, "name": sig_name, "code": None}
                if sig_name
                else None,
                "exit_code": ae.get("exit_status"),
                "faulting_process": {
                    "name": "app",
                    "pid": ae.get("pid"),
                    "role": "app",
                },
            }
        )

    elif fatal_lines:
        fl = fatal_lines[0]
        cite(fl["file"], fl["line"], fl["excerpt"])
        sig_id = _match_signature([], [fl["reason"]])
        verdict.update(
            {
                "kind": "abort"
                if (
                    "abort" in fl["reason"].lower()
                    or "exception" in fl["reason"].lower()
                    or "fatal error" in fl["reason"].lower()
                )
                else "crash",
                "severity": "fatal",
                "summary": "{} fatal error: {}".format(fl["who"], fl["reason"][:140]),
                "abort_reason": fl["reason"],
                "faulting_process": {
                    "name": fl["who"],
                    "pid": None,
                    "role": "daemon" if _is_daemon_name(fl["who"]) else "app",
                },
                "signature": sig_id,
            }
        )

    # Priority 9: Timeout / Hang (timeline no-first-ui, session failed/timeout, plan timeout, agent-call timeout)
    elif _is_timeout_or_hang(
        sess, timeline_end, timeline_has_first_ui, last_call_timeout, plan_timeouts
    ):
        if timeline_end and not timeline_has_first_ui:
            ln, row = timeline_end
            cite(timeline_rel or "timeline.jsonl", ln, row.get("reason") or "run ended")
            reason = row.get("reason") or "no first UI before timeout"
            verdict.update(
                {
                    "kind": "timeout",
                    "severity": "fatal",
                    "summary": f"Startup stall / timeout: {reason} (no first UI captured).",
                    "abort_reason": str(reason),
                    "faulting_process": {"name": "app", "pid": None, "role": "app"},
                    "signature": "startup-stall",
                }
            )
        elif plan_timeouts:
            disp, ln, ex = plan_timeouts[0]
            cite(disp, ln, ex)
            verdict.update(
                {
                    "kind": "hang",
                    "severity": "error",
                    "summary": f"Input/UI hang: injected input plan timed out ({disp}:{ln:d}).",
                    "faulting_process": {"name": "app", "pid": None, "role": "app"},
                    "signature": "input-stall",
                }
            )
        elif last_call_timeout:
            ln, argv0, msg = last_call_timeout
            cite(
                "agent-calls.jsonl",
                ln,
                "{} timeout: {}".format(argv0[0] if argv0 else "cmd", msg),
            )
            verdict.update(
                {
                    "kind": "timeout",
                    "severity": "error",
                    "summary": "Command timeout during {}: {}".format(
                        argv0[0] if argv0 else "run", msg
                    ),
                    "abort_reason": msg,
                    "faulting_process": {"name": "app", "pid": None, "role": "app"},
                }
            )
        else:
            reason = str(sess.get("reason") or "session failed without first UI")
            cite(
                "session.json",
                1,
                "state={} reason={}".format(sess.get("state"), reason),
            )
            verdict.update(
                {
                    "kind": "timeout",
                    "severity": "fatal",
                    "summary": f"Run timed out / stalled: {reason[:140]}",
                    "abort_reason": reason,
                    "faulting_process": {"name": "app", "pid": None, "role": "app"},
                }
            )

    # Priority 10: Clean / healthy run
    elif (
        sess.get("state") in ("ready", "ended")
        and sess.get("ui") is not False
        and sess.get("runsh_exit") in (None, 0)
    ):
        verdict.update(
            {
                "kind": "ok",
                "severity": "ok",
                "summary": "Run is {} with no crash, hang, OOM, or limit failure detected.".format(
                    sess.get("state")
                ),
            }
        )

    for frame in verdict["stack_frames"]:
        source, _, line = (frame.get("source") or "").rpartition(":")
        if source and line.isdecimal():
            cite(
                source,
                int(line),
                frame.get("symbol") or frame.get("image") or frame.get("address"),
            )

    # Also add supporting evidence citations from top anomalies if evidence list has room
    for a in anomalies[-4:]:
        cite(a["file"], a["line"], a.get("excerpt") or a.get("detail"))

    hints = _classify_hints(
        verdict,
        cgroup_oom_hits,
        cgroup_pids_hits,
        limit_hits_actual,
        anomalies,
        counts_by_kind,
        evidence,
        trusted_files,
    )
    return verdict, hints


def _is_timeout_or_hang(
    sess: Record,
    timeline_end: tuple[int, Record] | None,
    timeline_has_first_ui: bool,
    last_call_timeout: tuple[int, list[Any], str | None] | None,
    plan_timeouts: list[tuple[str, int, str]],
) -> bool:
    if timeline_end and not timeline_has_first_ui:
        reason = str(timeline_end[1].get("reason") or "").lower()
        if any(
            w in reason
            for w in ("timeout", "bound", "no-first-ui", "stall", "hang", "watchdog")
        ):
            return True
    if plan_timeouts or last_call_timeout:
        return True
    if sess.get("ui") is False:
        return True
    reason = str(sess.get("reason") or "").lower()
    if sess.get("state") == "failed" and any(
        w in reason
        for w in ("timeout", "timed out", "no first ui", "stall", "hang", "bound")
    ):
        return True
    return False


def _top_frame_label(frames: list[Record]) -> str:
    if not frames:
        return ""
    fr = frames[0]
    if fr.get("symbol"):
        return (
            "{} ({})".format(fr["symbol"], fr["image"])
            if fr.get("image")
            else fr["symbol"]
        )
    if fr.get("image") and fr.get("offset"):
        return "{}+{}".format(fr["image"], fr["offset"])
    return fr.get("address") or ""


def _map_run_state(verdict_kind: str, sess: Record) -> str:
    mapping = {
        "crash": "crashed",
        "abort": "crashed",
        "oom": "oom",
        "resource-limit": "limit-hit",
        "timeout": "hung",
        "hang": "hung",
        "daemon-crash-loop": "failed",
        "exit-nonzero": "exited",
    }
    if verdict_kind in mapping:
        return mapping[verdict_kind]
    if sess.get("state"):
        return str(sess["state"])
    return "ok" if verdict_kind == "ok" else "unknown"


def _classify_hints(
    verdict: Record,
    cgroup_oom_hits: list[tuple[str, int, str, int, str]],
    cgroup_pids_hits: list[tuple[str, int, int, str]],
    limit_hits_actual: list[tuple[str, int, Record, str]],
    anomalies: list[Record],
    counts_by_kind: dict[str, int],
    evidence: list[Record],
    trusted_files: set[str],
) -> Record:
    citations = ["{}:{:d}".format(e["file"], e["line"]) for e in evidence[:6]]
    kind = verdict["kind"]
    sig_id = verdict.get("signature")
    frames = verdict.get("stack_frames") or []
    proc = verdict.get("faulting_process") or {}
    top_img = frames[0].get("image") if frames else None
    top_sym = frames[0].get("symbol") if frames else None
    unknown_frame = {None, "", "??", "???", "unknown", "unmapped", "<unknown>", "-"}
    has_attributable_frame = (
        top_img not in unknown_frame or top_sym not in unknown_frame
    )

    next_actions = []
    if kind in ("oom", "resource-limit"):
        layer = "resource-limit"
        confidence = "high"
        if cgroup_oom_hits:
            rationale = "The runner recorded an OOM kill in the launch cgroup."
            next_actions.append(
                {
                    "layer": "resource-limit",
                    "action": "Inspect memory growth before the OOM kill and reduce peak allocation or raise device memory budget.",
                    "command": "frostline stats --seconds 5 --json",
                    "evidence": [f"{h[0]}:{h[1]:d}" for h in cgroup_oom_hits[:3]]
                    or citations,
                }
            )
        elif cgroup_pids_hits:
            rationale = "cgroup pids.max / TasksMax ceiling was reached, blocking thread or process creation."
            next_actions.append(
                {
                    "layer": "resource-limit",
                    "action": "Audit thread/process leaks or raise the device TasksMax/pids.max budget.",
                    "command": "frostline ps --json",
                    "evidence": [f"{h[0]}:{h[1]:d}" for h in cgroup_pids_hits[:3]]
                    or citations,
                }
            )
        else:
            lim = limit_hits_actual[0][2]
            rationale = "Frostline fixed bound {} was hit ({}/{}, action={}).".format(
                lim["name"], lim.get("value"), lim.get("limit"), lim.get("action")
            )
            next_actions.append(
                {
                    "layer": "resource-limit",
                    "action": "Report Frostline limit {} (owner: {}) or stay below limit {}.".format(
                        lim["name"], lim.get("lane") or "runtime", lim.get("limit")
                    ),
                    "command": "frostline logs --run last --native --grep frostline-limit-hit",
                    "evidence": [f"{h[0]}:{h[1]:d}" for h in limit_hits_actual[:3]]
                    or citations,
                }
            )

    elif kind == "daemon-crash-loop":
        layer = "daemon"
        confidence = "high"
        rationale = (
            "A host/system daemon ({}) died or crash-looped during the run.".format(
                proc.get("name") or "daemon"
            )
        )
        next_actions.append(
            {
                "layer": "daemon",
                "action": "Inspect the daemon stderr log and restart the device cleanly with frostline down.",
                "command": "frostline logs --run last --service {} --tail 40".format(
                    proc.get("name")
                    if proc.get("name") not in (None, "darlingserver", "app")
                    else "list"
                ),
                "evidence": citations,
            }
        )

    elif kind in ("timeout", "hang") or sig_id in (
        "startup-stall",
        "input-stall",
        "render-watchdog",
    ):
        layer = "timeout"
        confidence = "medium"
        rationale = "The app or render loop stopped making progress before the timeout/watchdog bound."
        next_actions.append(
            {
                "layer": "timeout",
                "action": "Check UI tree/frames at stall time and capture thread stacks with --doctor if the hang reproduces.",
                "command": "frostline doctor --last --json",
                "evidence": citations,
            }
        )

    elif (
        (verdict.get("signal") or {}).get("name") == "SIGSEGV"
        or (verdict.get("signal") or {}).get("number") == 11
    ) and not has_attributable_frame:
        layer = "unknown"
        confidence = "low"
        rationale = "SIGSEGV was recorded without an attributable faulting frame."
        next_actions.append(
            {
                "layer": "unknown",
                "action": "Re-run with --doctor enabled to capture symbolizable fault frames.",
                "command": "frostline doctor --last --json",
                "evidence": citations,
            }
        )

    elif sig_id in (
        "libxpc-invalid-recv-port",
        "libdispatch-invalid-wlh",
        "libdispatch-workloop-return-uaf",
        "simple-abort",
        "attributegraph-precondition",
    ) or (top_img in RUNTIME_IMAGES and not _is_app_exception(verdict)):
        layer = "runtime"
        confidence = "medium"
        rationale = (
            (f"Matched known Frostline/Darling runtime signature {sig_id}.")
            if sig_id
            else (
                "Top faulting frame is inside runtime library {} ({}).".format(
                    top_img, top_sym or "unsymbolized"
                )
            )
        )
        next_actions.append(
            {
                "layer": "runtime",
                "action": "Inspect preceding Mach/XPC misses and ENOSYS syscalls around the faulting frame.",
                "command": "frostline doctor --last --json",
                "evidence": citations,
            }
        )

    elif kind in ("crash", "abort", "exit-nonzero"):
        # If no stack frames or only ENOSYS/XPC misses preceded an unknown crash, weigh runtime vs app.
        if (
            not frames
            and (
                counts_by_kind.get("enosys_syscall", 0) > 0
                or counts_by_kind.get("mach_xpc_miss", 0) >= 3
            )
            and not _is_app_exception(verdict)
        ):
            layer = "runtime"
            confidence = "medium"
            rationale = "Crash occurred with unimplemented syscalls or Mach/XPC misses and no app-level exception."
            next_actions.append(
                {
                    "layer": "runtime",
                    "action": "Check the cited ENOSYS / Mach lookup failures immediately before exit.",
                    "command": "frostline doctor --last --json",
                    "evidence": citations,
                }
            )
        else:
            layer = "app"
            confidence = (
                "medium"
                if (has_attributable_frame or _is_app_exception(verdict))
                else "low"
            )
            rationale = (
                "Fault originated in application code or an uncaught app exception."
            )
            next_actions.append(
                {
                    "layer": "app",
                    "action": "Inspect the top application stack frame / exception reason and reproduce with native logs.",
                    "command": "frostline logs --run last --native --tail 40",
                    "evidence": citations,
                }
            )

    elif kind == "ok":
        layer = "none"
        confidence = "high"
        rationale = "No fatal fault or resource exhaustion observed."
        next_actions.append(
            {
                "layer": "none",
                "action": "Run looks healthy; inspect native logs if unexpected app behavior occurred.",
                "command": "frostline run show --json",
                "evidence": citations,
            }
        )
    else:
        layer = "unknown"
        confidence = "low"
        rationale = "Insufficient crash or timeout artifacts in the run directory to classify a root cause."
        next_actions.append(
            {
                "layer": "unknown",
                "action": "Re-run with --doctor enabled to capture signal traces and stall snapshots.",
                "command": "frostline doctor --last --json",
                "evidence": citations,
            }
        )

    # Secondary hint if significant Mach/XPC misses or ENOSYS syscalls accompanied an app/timeout failure
    if layer != "runtime" and (
        counts_by_kind.get("enosys_syscall", 0) > 0
        or counts_by_kind.get("mach_xpc_miss", 0) > 0
    ):
        rt_cites = [
            "{}:{:d}".format(a["file"], a["line"])
            for a in anomalies
            if a["kind"] in ("enosys_syscall", "mach_xpc_miss")
        ][-4:]
        if rt_cites:
            next_actions.append(
                {
                    "layer": "runtime",
                    "action": "Review {:d} Mach/XPC miss(es) and {:d} ENOSYS syscall(s) recorded before failure.".format(
                        counts_by_kind.get("mach_xpc_miss", 0),
                        counts_by_kind.get("enosys_syscall", 0),
                    ),
                    "command": "frostline doctor --last --json",
                    "evidence": rt_cites,
                }
            )

    for hint in next_actions:
        hint["evidence_sources"] = [
            {
                "source": source,
                "trust": "runner-written"
                if source.rpartition(":")[0] in trusted_files
                else "app-writable",
            }
            for source in hint["evidence"]
        ]
    return {
        "suspected_layer": layer,
        "confidence": confidence,
        "rationale": rationale,
        "next_actions": next_actions[:5],
    }


def _is_app_exception(verdict: Record) -> bool:
    reason = str(verdict.get("abort_reason") or "").lower()
    summary = str(verdict.get("summary") or "").lower()
    return any(
        w in reason or w in summary
        for w in (
            "uncaught exception",
            "nsexception",
            "fatal error:",
            "unhandled js exception",
            "rctredbox",
            "swift",
        )
    )


def _enforce_output_budget(out: Record, max_bytes: int = MAX_OUTPUT_BYTES) -> Record:
    """Guarantee the serialized JSON response never exceeds max_bytes."""

    def encoded_len(obj: JsonValue) -> int:
        return len(
            json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )

    if encoded_len(out) <= max_bytes:
        return out
    out["truncated"] = True
    # 1) Trim anomaly excerpts first, then trim oldest anomalies
    for item in out["anomalies"]["items"]:
        if "excerpt" in item and len(item["excerpt"]) > 100:
            item["excerpt"] = item["excerpt"][:97] + "..."
    while encoded_len(out) > max_bytes and len(out["anomalies"]["items"]) > 10:
        out["anomalies"]["items"].pop(0)
        out["anomalies"]["returned"] = len(out["anomalies"]["items"])
    # 2) Trim UI top-level views
    while encoded_len(out) > max_bytes and len(out["ui_state"]["top_level_views"]) > 5:
        out["ui_state"]["top_level_views"].pop()
    # 3) Trim stack frames
    while encoded_len(out) > max_bytes and len(out["verdict"]["stack_frames"]) > 8:
        out["verdict"]["stack_frames"].pop()
    # 4) Trim evidence excerpts
    for ev in out["verdict"]["evidence"]:
        if len(ev.get("excerpt", "")) > 100:
            ev["excerpt"] = ev["excerpt"][:97] + "..."
    return out


# ----------------------------------------------------------------------------------------------------
# Human rendering & standalone CLI
# ----------------------------------------------------------------------------------------------------
def render_human(o: Record) -> list[str]:
    v = o.get("verdict") or {}
    h = o.get("hints") or {}
    an = o.get("anomalies") or {}
    ui = o.get("ui_state") or {}
    run = o.get("run") or {}
    lines = [
        "Autopsy {} [{} / {}]: {}".format(
            run.get("name") or "?",
            v.get("kind", "unknown"),
            h.get("suspected_layer", "unknown"),
            v.get("summary") or "",
        ),
    ]
    if v.get("signal") or v.get("exit_code") is not None:
        sig = v.get("signal") or {}
        lines.append(
            "  Death     signal={} exit_code={} process={}".format(
                sig.get("name") or "-",
                v.get("exit_code") if v.get("exit_code") is not None else "-",
                (v.get("faulting_process") or {}).get("name") or "-",
            )
        )
    for fr in (v.get("stack_frames") or [])[:6]:
        loc = fr.get("symbol") or (
            "{}+{}".format(fr["image"], fr["offset"])
            if fr.get("image") and fr.get("offset")
            else fr.get("address") or "?"
        )
        lines.append(
            "  #{:d}        {} ({})".format(
                fr.get("index", 0), loc, fr.get("symbolized_by") or "raw"
            )
        )
    lines.append(
        "  Anomalies {:d} total ({:d} shown): {}".format(
            an.get("total_seen", 0),
            an.get("returned", 0),
            ", ".join(
                (f"{k}={c:d}" for k, c in (an.get("counts_by_kind") or {}).items() if c)
            )
            or "none",
        )
    )
    if ui.get("available") or ui.get("frames"):
        foc = (
            (ui.get("focused_element") or {}).get("label")
            or (ui.get("focused_element") or {}).get("id")
            or "none"
        )
        lines.append(
            "  UI        nodes={:d} alerts={:d} focused={} frames={:d}".format(
                ui.get("node_count", 0),
                len(ui.get("visible_alerts") or []),
                foc,
                len(ui.get("frames") or []),
            )
        )
    if h.get("rationale"):
        lines.append(
            "  Suspect   {} ({}): {}".format(
                h.get("suspected_layer"), h.get("confidence"), h.get("rationale")
            )
        )
    for act in (h.get("next_actions") or [])[:2]:
        cites = ", ".join(act.get("evidence") or [])
        lines.append(
            "  Next      {}{}".format(act.get("action"), f" [{cites}]" if cites else "")
        )
    if o.get("next"):
        lines.append("  Command   {}".format(o["next"]))
    return lines


def _autopsy_extra_roots(s: Record, state: Path) -> dict[str, str]:
    """Trusted sibling directories (app_run, frames) inside Frostline state for a verified session."""
    out = {}
    if not isinstance(s, dict):
        return out
    try:
        state_real = str(state.resolve())
    except OSError:
        return out
    for key in ("app_run", "frames"):
        raw = s.get(key)
        if not raw or not isinstance(raw, str):
            continue
        clean = raw.rstrip(os.sep)
        if os.path.islink(clean) or not os.path.isdir(clean):
            continue
        try:
            real = os.path.realpath(clean)
        except OSError:
            continue
        if real == state_real or real.startswith(state_real + os.sep):
            out[key] = real
    return out


def cli(
    a: argparse.Namespace,
    session_file: Path,
    runs: Path,
    state: Path,
    config: Record,
    device: str | None,
    member: str | None,
    fail: Callable[..., Exception],
) -> Record:
    import frostline_report as FR
    import frostline_runs as FRU
    import frostline_users as USERS

    run_arg = getattr(a, "run", None)
    try:
        active = SafeRoot(session_file.parent).read_json(session_file.name)
    except OSError:
        active = None
    if not isinstance(active, dict) or not isinstance(active.get("run"), str):
        active = {}

    if run_arg and run_arg != "last" and not member and Path(run_arg).is_dir():
        run_dir = Path(run_arg)
    else:
        if (
            not run_arg
            and member
            and active
            and Path(active["run"]).is_dir()
            and USERS.read_owner(active["run"]) != member
        ):
            raise fail(
                "permission",
                "The run on this device belongs to another member.",
                next="frostline run list",
            )
        run_dir, why = FRU.resolve(
            run_arg, runs, active, owner=member, read_owner=USERS.read_owner
        )
        if run_dir is None:
            raise fail("not-found", why, next="frostline run list")
    if run_dir.is_symlink():
        raise fail(
            "permission",
            "Refused a symlinked run directory.",
            next="frostline run list",
        )
    try:
        in_state_runs = run_dir.resolve().parent == runs.resolve()
        if member and (not in_state_runs or USERS.read_owner(run_dir) != member):
            raise fail(
                "permission",
                "This run belongs to another member.",
                next="frostline run list",
            )
        # Only the controller's exact active session can name external evidence.
        verified = (
            active if in_state_runs and active.get("run") == str(run_dir) else None
        )
        saved = (
            SafeRoot(run_dir).read_json("session.json")
            if in_state_runs and not verified
            else None
        )
        s = verified or (saved if isinstance(saved, dict) else None)
        extra = _autopsy_extra_roots(verified, state) if verified else {}
        secrets = FR.gather_secrets(config, run_dir)
        return analyze_run(
            run_dir,
            device=device,
            session=s,
            extra_roots=extra,
            secrets=secrets,
            controller_state=state.resolve() if in_state_runs else None,
        )
    except PermissionError as e:
        raise fail("permission", str(e), next="frostline run list") from None
    except FileNotFoundError as e:
        raise fail("not-found", str(e), next="frostline run list") from None


def add_parser(sub: argparse._SubParsersAction, ex: Callable[..., Record]) -> None:
    au = sub.add_parser(
        "autopsy",
        help="fast structured JSON forensics bundle for a crashed, hung or failed run",
        **ex(
            "frostline autopsy --json",
            "frostline autopsy --run last --json",
            "frostline --device d2 autopsy --json",
        ),
    )
    au.add_argument(
        "--run",
        help='a run directory path, session id or "last" (default: the selected device\'s current or last run)',
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="frostline-autopsy", description=__doc__.split("\n\n")[0]
    )
    ap.add_argument("run", nargs="?", help="path to a Frostline run directory")
    ap.add_argument("--run", dest="run_opt", help="path to a Frostline run directory")
    ap.add_argument("--device", help="device label to include in the report")
    ap.add_argument(
        "--json", action="store_true", help="print structured JSON (default)"
    )
    a = ap.parse_args(argv)
    target = a.run_opt or a.run
    if not target:
        print(
            json.dumps(
                {
                    "ok": False,
                    "cmd": "autopsy",
                    "error": "usage",
                    "message": "run directory path required",
                    "next": "frostline autopsy --run PATH --json",
                }
            )
        )
        return 2
    try:
        res = analyze_run(target, device=a.device)
    except PermissionError as e:
        print(
            json.dumps(
                {
                    "ok": False,
                    "cmd": "autopsy",
                    "error": "permission",
                    "message": str(e),
                    "next": "frostline run list",
                }
            )
        )
        return 2
    except FileNotFoundError as e:
        print(
            json.dumps(
                {
                    "ok": False,
                    "cmd": "autopsy",
                    "error": "not-found",
                    "message": str(e),
                    "next": "frostline run list",
                }
            )
        )
        return 7
    if a.json or not sys.stdout.isatty():
        print(json.dumps(res, ensure_ascii=False, separators=(",", ":")))
    else:
        print("\n".join(render_human(res)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
