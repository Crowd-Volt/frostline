#!/usr/bin/env python3
"""lab 5 r33 (+ review fixes of #1183): the host side of device page merging (KSM).
`frostline_ksm.py status|enable|disable|team-allow|team-deny` (everything but status: root).

Launches mark their device tree for merging when the host's ksmd runs (launch.py ksm_plan, kill switch: variant token
`noksm` or FROSTLINE_KSM=off). This tool starts or stops ksmd with the settings measured in lab 5 r33:
  run=1, use_zero_pages=1, advisor_mode=scan-time, advisor_max_cpu=PCT (default 30 % of one CPU).

  enable [--max-cpu PCT] [--persist]   first records the scanner settings it found (/etc/frostline/ksm-prior.json, one record
                                       per boot, never overwritten by a second enable), then applies the settings above. A
                                       write that fails half way puts every setting back and the command fails (exit 1).
                                       Kernels before 6.9 have no advisor: ksmd keeps its fixed scan rate and the output says
                                       `max_cpu_applied: false` with a warning.
  disable [--no-persist]               routine stop: run=0. ksmd stops scanning and the pages already merged STAY merged, so a
                                       service stop or restart never asks the host for the memory back. Restores the recorded
                                       use_zero_pages / advisor settings.
  disable --unmerge [--force]          the explicit host-wide unmerge (run=2): every merged page becomes a private copy. It
                                       refuses when MemAvailable is below what the merged pages are saving (+10 %) unless
                                       --force, and reports `unmerge_complete: false` when the kernel stopped part way (it can
                                       leave some mappings shared after a failed unmerge).
  team-allow --accept-side-channel     the admin's opt-in for a TEAM box (see below). team-deny withdraws it and reports how
                                       many processes are still marked (recycle those devices: frostline down, then up).
  --persist / --no-persist             write or remove a boot unit (frostline-ksm.service) that re-applies `enable` at boot and
                                       runs the routine `disable` at stop. It points root's systemd at the INSTALLED copy of
                                       this file only: the file and every directory above it must be owned by root and not
                                       group- or world-writable (the kit's own root-owned tree). From a checkout it refuses.

Team boxes (the group frostline-users exists): launches do NOT mark their devices by default, and a member's `ksm` token or
FROSTLINE_KSM=on does not change that. Merged pages are copy-on-write: the timing of a write to a page tells a device whether
another device holds the same page, a side channel BETWEEN MEMBERS. Only `team-allow --accept-side-channel` (root writes
/etc/frostline/ksm-team, which members cannot) turns it on for the box. KSM itself is host-wide: it never stops a native process
that registers its own memory.

Kernel floor: PR_SET_MEMORY_MERGE exists from Linux 6.4, but the mark survives exec only from 6.10 (before that a successful
prctl in the worker does not reach the runner's exec'd processes). Frostline's installer needs 6.11+ (PROCMAP_QUERY).
Prints one JSON object. Exit 0 ok, 1 failure, 2 usage.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(os.environ.get("FROSTLINE_KSM_SYSFS", "/sys/kernel/mm/ksm"))
UNIT = Path(
    os.environ.get("FROSTLINE_KSM_UNIT", "/etc/systemd/system/frostline-ksm.service")
)
TEAM_OPTIN = Path(os.environ.get("FROSTLINE_KSM_TEAM_OPTIN", "/etc/frostline/ksm-team"))
PRIOR = Path(os.environ.get("FROSTLINE_KSM_PRIOR", "/etc/frostline/ksm-prior.json"))
PROC = Path(os.environ.get("FROSTLINE_KSM_PROC", "/proc"))
MEMINFO = Path(os.environ.get("FROSTLINE_KSM_MEMINFO", "/proc/meminfo"))
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
KEYS = (
    "run",
    "use_zero_pages",
    "advisor_mode",
    "advisor_max_cpu",
    "pages_to_scan",
    "sleep_millisecs",
    "smart_scan",
    "pages_shared",
    "pages_sharing",
    "ksm_zero_pages",
    "general_profit",
    "full_scans",
)
TUNABLES = (
    "use_zero_pages",
    "advisor_mode",
    "advisor_max_cpu",
)  # what `enable` changes besides run
DEFAULT_MAX_CPU = 30
SAFE_PATH = re.compile(r"[A-Za-z0-9_./+-]+")
TRUST_UID = 0  # who must own what root trusts; tests point these two at a temporary tree they own
TRUST_STOP: Path | None = None

KsmSettings = dict[str, int | str | None]


def _read(name: str) -> int | str | None:
    try:
        v = (ROOT / name).read_text().strip()
    except OSError:
        return None
    if "[" in v:  # advisor_mode prints "none [scan-time]"
        return v[v.index("[") + 1 : v.index("]")]
    return int(v) if v.lstrip("-").isdigit() else v


def _is_root() -> bool:
    return os.geteuid() == 0


def trusted_chain(
    path: str | Path, uid: int | None = None, stop: str | Path | None = None
) -> tuple[bool, str]:
    """(ok, reason): `path` and every directory above it (up to `stop`, exclusive; default: all the way to /) belong to `uid`
    and are not group- or world-writable, and no component is a link. This is what makes a file safe for root to execute or
    to trust: nobody else can swap it or anything above it."""
    uid = TRUST_UID if uid is None else uid
    stop = TRUST_STOP if stop is None else stop
    p = Path(os.path.abspath(path))
    stop = Path(os.path.abspath(stop)) if stop else None
    cur = p
    while True:
        if stop is not None and cur == stop:
            return True, "ok"
        try:
            st = os.lstat(cur)
        except OSError as e:
            return False, f"{cur}: {e.strerror or e}"
        if (st.st_mode & 0o170000) == 0o120000:
            return False, f"{cur} is a symbolic link"
        if st.st_uid != uid:
            return False, f"{cur} is owned by uid {st.st_uid}, not {uid}"
        if st.st_mode & 0o022:
            return (
                False,
                f"{cur} is writable by group or others (mode {st.st_mode & 0o7777:o})",
            )
        if cur.parent == cur:
            return True, "ok"
        cur = cur.parent


def team_optin(
    path: str | Path | None = None,
    uid: int | None = None,
    stop: str | Path | None = None,
) -> tuple[bool, str]:
    """(ok, why): the admin's protected opt-in for KSM on a team box is a regular file only root could have written."""
    path = Path(path) if path else TEAM_OPTIN
    ok, why = trusted_chain(path, uid, stop)
    if not ok:
        return False, f"no trusted opt-in ({why})"
    if not path.is_file():
        return False, f"no trusted opt-in ({path} is not a file)"
    return True, f"admin opt-in {path}"


def marked_processes(proc: str | Path | None = None) -> int | None:
    """how many processes are registered for merging (/proc/PID/ksm_stat: ksm_merge_any: yes); readable only for the
    processes the caller may inspect, so root sees all"""
    proc = Path(proc) if proc else PROC
    n = 0
    try:
        entries = [e for e in os.listdir(proc) if e.isdigit()]
    except OSError:
        return None
    for e in entries:
        try:
            if "ksm_merge_any: yes" in (proc / e / "ksm_stat").read_text():
                n += 1
        except OSError:
            continue
    return n


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("{} timed out after 60 s".format(" ".join(cmd))) from e
    except OSError as e:
        raise RuntimeError(f"{cmd[0]}: {e.strerror or e}") from e


def _systemctl(*args: str) -> subprocess.CompletedProcess[str]:
    """a systemctl call that must succeed: a nonzero exit or a timeout is an error, never a silent pass"""
    r = _run(["systemctl"] + list(args))
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip()[-300:]
        raise RuntimeError(
            f"systemctl {' '.join(args)} failed (exit {r.returncode}): {detail}"
        )
    return r


def unit_enabled() -> bool | None:
    """whether systemd itself says the boot unit is enabled (a unit file on disk proves nothing): True / False / None unknown"""
    if not UNIT.exists():
        return False
    try:
        r = _run(["systemctl", "is-enabled", UNIT.name])
    except RuntimeError:
        return None
    return (r.stdout or "").strip() == "enabled"


def status() -> dict[str, Any]:
    st: dict[str, Any] = {k: _read(k) for k in KEYS}
    st["available"] = ROOT.is_dir()
    st["unit_present"] = UNIT.exists()
    st["persist"] = bool(unit_enabled())
    st["team_optin"] = team_optin()[0]
    st["marked_processes"] = marked_processes()
    st["saved_pages"] = _saved_pages(st)
    return st


def _saved_pages(st: dict[str, Any]) -> int:
    shared = st.get("pages_shared")
    sharing = st.get("pages_sharing")
    zero = st.get("ksm_zero_pages")
    shared = shared if isinstance(shared, int) else 0
    sharing = sharing if isinstance(sharing, int) else 0
    zero = zero if isinstance(zero, int) else 0
    return max(sharing - shared, 0) + max(zero, 0)


def _write(name: str, value: int | str) -> None:
    (ROOT / name).write_text(f"{value}\n")


def _boot_id() -> str:
    try:
        return BOOT_ID.read_text().strip()
    except OSError:
        return ""


def _snapshot() -> KsmSettings:
    return {k: _read(k) for k in ("run",) + TUNABLES if (ROOT / k).exists()}


def _restore(snap: KsmSettings) -> list[str]:
    """put recorded settings back, best effort (a restore must not hide the error that made us call it)"""
    failed = []
    for k in ("run",) + TUNABLES[::-1]:
        if (value := snap.get(k)) is not None and _read(k) != value:
            try:
                _write(k, value)
            except OSError as e:
                failed.append(f"{k}: {e.strerror or e}")
    return failed


def _save_prior(snap: KsmSettings) -> KsmSettings:
    """the settings found before the first enable of this boot; a second enable keeps the first record (it would otherwise
    record our own settings as the 'previous' ones)"""
    try:
        cur = json.loads(PRIOR.read_text())
        if cur.get("boot_id") == _boot_id():
            return cur["settings"]
    except (OSError, ValueError, KeyError):
        pass
    PRIOR.parent.mkdir(parents=True, exist_ok=True)
    tmp = PRIOR.with_name(PRIOR.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps({"boot_id": _boot_id(), "settings": snap}) + "\n")
    os.replace(tmp, PRIOR)
    return snap


def _load_prior() -> KsmSettings | None:
    try:
        cur = json.loads(PRIOR.read_text())
        return cur["settings"] if cur.get("boot_id") == _boot_id() else None
    except (OSError, ValueError, KeyError):
        return None


def enable(max_cpu: int = DEFAULT_MAX_CPU) -> dict[str, Any]:
    if not ROOT.is_dir():
        raise RuntimeError(f"this kernel has no KSM ({ROOT})")
    prior = _save_prior(_snapshot())
    before = _snapshot()
    warnings = []
    try:
        _write("use_zero_pages", 1)
        has_advisor = (ROOT / "advisor_mode").exists()
        if has_advisor:  # Linux 6.9+: ksmd sizes its own scan rate within the CPU cap
            _write("advisor_mode", "scan-time")
            _write("advisor_max_cpu", int(max_cpu))
        else:
            warnings.append(
                f"no scan-time advisor in this kernel (before Linux 6.9): the CPU cap {int(max_cpu)} % is NOT applied, "
                f"ksmd keeps its fixed scan rate (pages_to_scan={_read('pages_to_scan')}, "
                f"sleep_millisecs={_read('sleep_millisecs')})"
            )
        _write("run", 1)
    except OSError as e:
        failed = _restore(before)
        raise RuntimeError(
            "writing the KSM settings failed ({}); previous settings restored{}".format(
                e.strerror or e,
                ("; could not restore: " + ", ".join(failed)) if failed else "",
            )
        ) from e
    out = status()
    out["max_cpu_applied"] = has_advisor
    out["prior"] = prior
    if warnings:
        out["warnings"] = warnings
    return out


def _mem_available() -> int | None:
    try:
        for line in MEMINFO.read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def disable(unmerge: bool = False, force: bool = False) -> dict[str, Any]:
    """routine stop (run=0: stop scanning, merged pages stay) or, with unmerge, the explicit host-wide unmerge (run=2)"""
    if not ROOT.is_dir():
        return status()
    prior = _load_prior()
    if unmerge and not force:
        saved = _saved_pages(status()) * (
            os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
        )
        avail = _mem_available()
        if avail is not None and avail < saved * 1.1:
            raise RuntimeError(
                f"refusing to unmerge: the merged pages save {saved >> 20} MiB and the host has "
                f"{avail >> 20} MiB available; free memory first (recycle devices) or pass --force"
            )
    err = None
    try:
        _write("run", 2 if unmerge else 0)
    except OSError as e:
        err = e
    failed = _restore(
        {k: v for k, v in (prior or {}).items() if k != "run"}
    )  # use_zero_pages and the advisor, as found
    if prior is not None and not failed:
        try:
            PRIOR.unlink()
        except OSError:
            pass
    out = status()
    out["unmerge_requested"] = bool(unmerge)
    if unmerge:
        out["unmerge_complete"] = err is None and out["saved_pages"] == 0
    if prior is None:
        out.setdefault("warnings", []).append(
            "no recorded previous settings for this boot: the scanner settings were left as they are"
        )
    if err is not None:
        raise RuntimeError(
            f"writing run={2 if unmerge else 0} failed ({err.strerror or err}); the kernel may have stopped part way "
            f"and left some pages shared: {out['saved_pages']} page(s) still saved"
        ) from err
    return out


def unit_text(max_cpu: int, script: str | Path | None = None) -> str:
    """the boot unit. Refuses a script root should not run: it must be the installed, root-owned copy (see trusted_chain)."""
    me = Path(script).resolve() if script else Path(__file__).resolve()
    ok, why = trusted_chain(me)
    if not ok:
        raise RuntimeError(
            "refusing to persist: boot units run this file as root, so it must be the root-owned copy installed "
            f"with the kit ({why})"
        )
    if not SAFE_PATH.fullmatch(str(me)):
        raise RuntimeError(f"refusing to persist: unusual characters in the path {me}")
    return (
        "[Unit]\nDescription=Frostline: start ksmd for device page merging (frostline_ksm.py)\n"
        "After=local-fs.target\n\n[Service]\nType=oneshot\nRemainAfterExit=yes\n"
        f"ExecStart=/usr/bin/python3 -I -B {me} enable --max-cpu {int(max_cpu)}\n"
        f"ExecStop=/usr/bin/python3 -I -B {me} disable\n\n"
        "[Install]\nWantedBy=multi-user.target\n"
    )


def persist(on: bool, max_cpu: int) -> None:
    if on:
        text = unit_text(max_cpu)
        tmp = UNIT.with_name(UNIT.name + f".tmp{os.getpid()}")
        tmp.write_text(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, UNIT)
        try:
            _systemctl("daemon-reload")
            _systemctl("enable", UNIT.name)
        except RuntimeError:
            try:  # do not leave a unit that looks installed but is not enabled
                UNIT.unlink()
                _run(["systemctl", "daemon-reload"])
            except (OSError, RuntimeError):
                pass
            raise
    elif UNIT.exists():
        _systemctl("disable", UNIT.name)
        UNIT.unlink()
        _systemctl("daemon-reload")  # after the file is gone, so systemd forgets it


def team_allow(accept: bool) -> None:
    if not accept:
        raise RuntimeError(
            "team-allow needs --accept-side-channel: merged pages let one member's device learn, from the timing "
            "of a write, that another member's device holds the same page"
        )
    if not _is_root():
        raise RuntimeError("team-allow must run as root")
    ok, why = trusted_chain(TEAM_OPTIN.parent)
    if not ok:
        raise RuntimeError(f"refusing to write the opt-in: {why}")
    tmp = TEAM_OPTIN.with_name(TEAM_OPTIN.name + f".tmp{os.getpid()}")
    tmp.write_text(
        json.dumps(
            {
                "allowed": True,
                "by_uid": os.geteuid(),
                "at": int(time.time()),
                "risk": "cross-member timing side channel on merged pages",
            }
        )
        + "\n"
    )
    os.chmod(tmp, 0o644)
    os.replace(tmp, TEAM_OPTIN)


def team_deny() -> None:
    if not _is_root():
        raise RuntimeError("team-deny must run as root")
    try:
        TEAM_OPTIN.unlink()
    except FileNotFoundError:
        pass


def main(argv: list[str]) -> int:
    cmds = ("status", "enable", "disable", "team-allow", "team-deny")
    if not argv or argv[0] not in cmds:
        print((__doc__ or "").strip(), file=sys.stderr)
        return 2
    max_cpu = DEFAULT_MAX_CPU
    if "--max-cpu" in argv:
        i = argv.index("--max-cpu")
        try:
            max_cpu = int(argv[i + 1])
        except (IndexError, ValueError):
            return 2
        if not 1 <= max_cpu <= 100:
            return 2
    flags = {
        "--max-cpu",
        "--persist",
        "--no-persist",
        "--unmerge",
        "--force",
        "--accept-side-channel",
    }
    if any(a.startswith("--") and a not in flags for a in argv[1:]):
        return 2
    cmd = argv[0]
    out = {}
    try:
        if cmd == "enable":
            if "--persist" in argv:
                unit_text(
                    max_cpu
                )  # refuse an untrusted script BEFORE any host setting changes
            out = enable(max_cpu)
            if "--persist" in argv:
                try:
                    persist(True, max_cpu)
                except (OSError, RuntimeError) as e:
                    print(
                        json.dumps(
                            dict(
                                out,
                                ok=False,
                                cmd=cmd,
                                persist=False,
                                error=f"enabled, but not persisted: {e}",
                            )
                        )
                    )
                    return 1
                out["persist"] = bool(unit_enabled())
        elif cmd == "disable":
            out = disable("--unmerge" in argv, "--force" in argv)
            if "--no-persist" in argv:
                persist(False, max_cpu)
                out["persist"] = bool(unit_enabled())
        elif cmd == "team-allow":
            team_allow("--accept-side-channel" in argv)
            out = status()
        elif cmd == "team-deny":
            team_deny()
            out = status()
            if out.get("marked_processes"):
                out["note"] = (
                    f"{out['marked_processes']} process(es) are still marked for merging "
                    "(launched before the opt-in was withdrawn): recycle their devices (frostline down, then up); "
                    "new launches on a team box are explicitly unmarked, and disable --unmerge gives the memory back box-wide"
                )
        else:
            out = status()
    except (OSError, RuntimeError) as e:
        print(json.dumps({"ok": False, "cmd": cmd, "error": str(e)}))
        return 1
    print(json.dumps(dict(out, ok=True, cmd=cmd)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
