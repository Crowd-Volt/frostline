"""CLI declarations and effects for lifecycle."""

import argparse
import contextlib
import fcntl
import functools
import json
import math
import os
import re
import shutil
import signal
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any, Never

from .host import Host
from .schema import Result
from .specs import ADD as ADD
from .specs import DATA as DATA
from .specs import DOWN as DOWN
from .specs import RELAUNCH as RELAUNCH
from .specs import REMOVE as REMOVE
from .specs import TEST as TEST
from .specs import AddArgs as AddArgs
from .specs import DataArgs as DataArgs
from .specs import DownArgs as DownArgs
from .specs import RelaunchArgs as RelaunchArgs
from .specs import RemoveArgs as RemoveArgs
from .specs import TestArgs as TestArgs


def add(a: AddArgs | argparse.Namespace, host: Host) -> Result:
    """devx: copy a simulator build into STATE/apps once, checked; then one warm-up launch does its one-time work.
    lab 4 L4-0136: a build already added under this name from the same source (H.source_sig; the client sends it for a streamed
    add) whose copy is untouched is kept as it is ('unchanged': no copy, no warm-up), so its first-touch order records stay
    current; --force copies it again."""
    assert a.source is not None
    src = Path(a.source).expanduser()
    keep_name = a.name or (
        src.stem if a.source != "-" and src.suffix == ".app" else None
    )
    if keep_name is not None and (problem := host.USERS.app_name_error(keep_name)):
        raise host.Fail("usage", problem, next="frostline help add")
    owner = host.CALLER if host.MULTI else None
    shared = bool(getattr(a, "shared", False))
    requested_owner, separator, _ = (keep_name or "").partition("/")
    if (
        owner
        and not host.USERS.is_admin(owner)
        and (shared or (separator and requested_owner != owner))
    ):
        raise host.Fail(
            "permission",
            "member app uploads must use the caller's own registry namespace",
            next="frostline help add",
        )
    namespace = requested_owner if separator else owner if not shared else None
    if namespace and "." in namespace:
        raise host.Fail(
            "permission",
            "app registry namespace account names cannot contain dots",
            next="ask a box administrator for an account without dots",
        )

    sig = None
    if not getattr(a, "force", False):
        sig = (
            getattr(a, "source_sig", None)
            if a.source == "-"
            else (host.H.source_sig(src) if src.exists() else None)
        )
    if keep_name:
        keep_name = host.USERS.namespaced(keep_name, owner, shared)
        existing = host.H.apps_dir(host.CFG) / (keep_name + ".app")
        refused = (
            host.USERS.app_check(
                host.H.apps_dir(host.CFG),
                existing,
                owner,
                getattr(a, "owner_force", False),
                "add",
            )
            if owner and existing.exists()
            else None
        )
        if refused:
            raise host.Fail("permission", refused[0], next=refused[1])
        if (
            owner
            and "/" in keep_name
            and keep_name.split("/")[0] != owner
            and not existing.exists()
            and not (host.USERS.is_admin(owner) and getattr(a, "owner_force", False))
        ):
            raise host.Fail(
                "permission",
                "only {} (or an admin with --force) adds apps under {}/".format(
                    keep_name.split("/")[0], keep_name.split("/")[0]
                ),
                next="frostline add {} --name {}".format(
                    a.source, keep_name.split("/", 1)[1]
                ),
            )
    kept = host.H.added_unchanged(host.CFG, keep_name, sig)
    upload = bool(getattr(a, "_core_launch_upload", False))
    if (
        upload
        and not kept
        and keep_name
        and (host.H.apps_dir(host.CFG) / (keep_name + ".app")).exists()
        and host.H.added_via(host.CFG, keep_name) != "upload"
    ):  # REVIEW-1562-1563-r2 N1: a launch's upload replaces only an earlier upload, never an app someone added
        raise host.Fail(
            "usage",
            f"an app named {keep_name} is already registered, and a launch did not install it; launching this build "
            "would replace it",
            next=f"frostline add {a.source}   (replace it on purpose), or rename the .app bundle",
        )
    if (
        kept and not upload
    ):  # REVIEW-1578 r1 nit 3: an add of the same bytes makes the entry an added app again
        host.H.mark_added(host.CFG, keep_name)
    if kept:  # before any stdin is read: a streamed add of an unchanged build ends here (the client stops on the closed pipe)
        kept_result: Result = dict(kept, ok=True, unchanged=True)
        if host.INSTALLED and os.environ.get("FROSTLINE_LS_PREP", "on") != "off":
            need = host._app_needs_services(kept["path"], kept.get("bundle_id"))
            if need:
                kept_result["ls_prep"] = (
                    {"kept": host._ls_kept(kept["path"])}
                    if host._ls_kept(kept["path"])
                    else dict(host._bg_ls_queue(kept["path"]), why=need)
                )
        return kept_result
    if (
        a.source == "-"
    ):  # the client streams a tar from the caller's account (frostline_client.py)
        # lab 4 L4-0233 (#438 second review N5): an exclusive, unguessable name (R/tmp is writable by tools and apps)
        import tempfile

        (host.R / "tmp").mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            prefix="add-stdin-", suffix=".tar", dir=str(host.R / "tmp")
        )
        tmp = Path(tmp)
        try:
            with os.fdopen(fd, "wb") as f:
                remaining = host.H.APP_ARCHIVE_BYTES + (
                    128 << 20
                )  # include tar headers and padding
                while block := sys.stdin.buffer.read(min(1 << 20, remaining + 1)):
                    remaining -= len(block)
                    if remaining < 0:
                        raise host.Fail(
                            "usage", "the app input exceeds the archive byte limit"
                        )
                    f.write(block)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        src = tmp
    elif not src.exists():
        raise host.Fail(
            "usage",
            f"no file or folder at {src}",
            next="frostline add path/to/MyApp.app",
        )
    try:
        label = a.name or (getattr(a, "from_name", None) or src.name).split(".")[0]
        with (
            host.UIO.stage(f"Add {label}")
            if host.UIO.live and not host.GFLAGS["quiet"]
            else host._Null()
        ):

            def _check(dest: Path) -> None:
                r = host.USERS.app_check(
                    host.H.apps_dir(host.CFG),
                    dest,
                    owner,
                    getattr(a, "owner_force", False),
                    "add",
                )
                if r:
                    raise host.H.AddError(r[0], None, r[1])

            info = host.H.add_app(
                host.CFG,
                src,
                a.name,
                shown=getattr(a, "from_name", None),
                sig=sig,
                name_fn=(lambda n: host.USERS.namespaced(n, owner, shared))
                if owner
                else None,
                check=_check if owner else None,
                added_by=owner if shared else None,
                resources_only=getattr(a, "resources_only", False),
                private_work=getattr(a, "_core_app_work", None),
                via="upload" if upload else None,
            )
    except host.H.AddError as e:
        raise host.Fail("usage", e.what, why=e.why, next=e.nxt) from e
    except PermissionError as e:
        raise host.Fail(
            "usage",
            f"frostline can't read {src}",
            why=str(e),
            next=f"run it from your own account: frostline add {src}   (the frostline command copies it for you)",
        ) from e
    finally:
        if a.source == "-":
            src.unlink(missing_ok=True)
    out: Result = dict(info, ok=True)
    if not a.no_warm:
        s = host.read_session()
        if s and s.get("state") not in ("ended", "failed") and host.supervisor_alive(s):
            out["warm"] = {
                "skipped": "another app is running; it warms up on its first launch"
            }
        else:
            t = host.time.time()
            env = dict(os.environ, FROSTLINE_OUTPUT="json")
            cli = [sys.executable, "-B", str(Path(host.entry_file).resolve())]
            if host.DEVICE:
                cli += ["--device", host.DEVICE]
            stage = (
                host.UIO.stage("First launch of {}".format(info["name"])).__enter__()
                if host.UIO.live and not host.GFLAGS["quiet"]
                else None
            )
            # lab 4 L4-0117: the warm-up launch is traced (as prewarm traces its launches), so the order launch below has a
            # record of this app's files to evict first. Untraced, a fresh add had no seed record: nothing was evicted and the
            # order launch recorded every already-resident page of each file it opened (MEASURED c415p: Ice Cubes 3.17 GB,
            # 1.32 GB of it shared cache, `seeds: 0`; the replay then spent its whole 60 s deadline on it).
            shared = bool(host.DEVICE) and any(
                x.get("device") != host.DEVICE for _, x in host.live_sessions()
            )
            # canon4.19 goal 4: the first services launch on a host seeds the LaunchServices store (MEASURED canon4.19 r2 VMs: iSH's
            # warm-up first frame 123-125 s instead of ~12 s; one VM's later launches never drew). For an app that needs the services
            # while no registration is kept yet, the warm-up runs without them (first screen + screenshot only) and the background
            # job (bgcache device) seeds the store, keeps the app's registration and records its first-touch order
            ls_cold = bool(
                host.INSTALLED
                and os.environ.get("FROSTLINE_LS_PREP", "on") != "off"
                and host._app_needs_services(info["path"], info.get("bundle_id"))
                and not host._ls_any_kept()
            )
            p = host.subprocess.run(
                cli
                + [
                    "up",
                    "--app",
                    info["path"],
                    "--ui-timeout",
                    "150",
                    "--timeout",
                    "400",
                    "--minutes",
                    "10",
                ]
                + (["--variant", "noautoservices"] if ls_cold else []),
                capture_output=True,
                text=True,
                env=env if shared else dict(env, FROSTLINE_READAHEAD_TRACE="1"),
            )
            try:
                r: dict = json.loads(p.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                r = {"ok": False, "message": (p.stderr or p.stdout)[-300:]}
            w: dict = {
                "ok": bool(r.get("ok")),
                "message": r.get("message"),
                "first_frame_s": (r.get("boot") or {}).get("first_frame"),
                "run": r.get("run"),
            }
            if r.get("ok"):
                shot = host.warm_shots_dir(owner) / (
                    "{}-first.png".format(re.sub(r"[^0-9A-Za-z.-]+", "-", info["name"]))
                )
                shot.parent.mkdir(parents=True, exist_ok=True)
                front = [host.KIT_FRONT]
                if host.DEVICE:
                    front += ["--device", host.DEVICE]
                host.subprocess.run(
                    [*front, "screenshot", str(shot)], capture_output=True, env=env
                )
                w["screenshot"] = str(shot) if shot.exists() else None
            own = host.down_own(
                host.own_launch_session(r), "add: the warm-up launch"
            )  # REVIEW-1286 F8: never after a busy refusal
            stopped = (
                host.subprocess.run(cli + own, capture_output=True, env=env)
                if own
                else None
            )
            if (
                r.get("error") == "launch-failed"
                and w["message"]
                and stopped is not None
                and stopped.returncode == 0
            ):
                reason = w["message"].split("; the session is kept", 1)[0]
                w["message"] = reason + ". The warm-up session has ended."
            w["seconds"] = round(host.time.time() - t, 1)
            if ls_cold:
                w["services"] = (
                    "off for this warm-up; the background LaunchServices prep seeds the store and records the order"
                )
            over = (
                host._order_over_budget(w)
                if w["ok"] and not ls_cold and not shared
                else None
            )  # lab 4 L4-0140
            if over:  # bounded under host load: the warm launch's record, provisional; the background pass refines it
                o = host._order_provisional(
                    Path(info["path"]), argparse.Namespace(variant=None), over
                )
                w["order"] = {
                    k: o.get(k) for k in ("ok", "seconds", "order", "provisional")
                }
                w["seconds"] = round(host.time.time() - t, 1)
            elif (
                w["ok"] and not ls_cold
            ):  # canon4.12 r7 (lab 4 L4-0081): record the first-touch order (one evicted launch, ~15-20 s)
                o = host._prewarm_order(
                    cli,
                    env,
                    Path(info["path"]),
                    argparse.Namespace(variant=None, timeout=400),
                )
                w["order"] = {
                    k: o.get(k)
                    for k in (
                        "ok",
                        "seconds",
                        "first_frame_s",
                        "order",
                        "message",
                        "skipped",
                        "coverage",
                    )
                }
                w["seconds"] = round(host.time.time() - t, 1)
            if stage:
                (
                    stage.ok(
                        "first screen in {}".format(
                            host.U.human_time(w["first_frame_s"] or w["seconds"])
                        )
                    )
                    if w["ok"]
                    else stage.warn("no first screen")
                )
            out["warm"] = w
    # lab 2 C58: the LaunchServices store and this app's registration, in the background. canon4.18: opt-in
    # (FROSTLINE_LS_PREP=on): the prep held LAUNCH.lock, so the `up` right after `add` failed busy (MEASURED, r3 seal VM); for a
    # later `up --variant services`, run `frostline ls-prep APP` first
    # canon4.19 goal 4: the prep runs on the background-build device (bgcache), queued behind the cache build: it never holds
    # LAUNCH.lock, pauses while a foreground launch boots, and is on by default for an app that needs the services (FROSTLINE_LS_PREP=off)
    if host.INSTALLED and os.environ.get("FROSTLINE_LS_PREP", "on") != "off":
        need = host._app_needs_services(info["path"], info.get("bundle_id"))
        if need:
            out["ls_prep"] = (
                {"kept": host._ls_kept(info["path"])}
                if host._ls_kept(info["path"])
                else dict(host._bg_ls_queue(info["path"]), why=need)
            )
    return out


def remove(a: RemoveArgs | argparse.Namespace, host: Host) -> Result:
    """lab 4 L4-0224: remove an added app: the copy under STATE/apps and its sidecar records (launch settings, source
    signature, owner). Refused while a live session runs it, and for another caller's app (unless an admin with --force)."""
    with host.H.app_install_lock(host.CFG):
        hit = host._resolve_caller_app(a, a.target)
        if not hit or not host._is_added_app(hit):
            raise host.Fail(
                "not-found",
                f"no added app called {a.target!r}",
                apps=[x["name"] for x in host.H.list_apps(host.CFG)],
                next="frostline apps",
            )
        p = Path(hit)
        refused = host.USERS.app_check(
            host.H.apps_dir(host.CFG),
            p,
            host.CALLER if host.MULTI else None,
            getattr(a, "owner_force", False),
            "remove",
        )
        if refused:
            raise host.Fail("permission", refused[0], next=refused[1])
        for _sp, x in host.live_sessions():
            if (
                Path((x.get("app") or {}).get("source") or "/nonexistent").resolve()
                == p.resolve()
            ):
                raise host.Fail(
                    "busy",
                    "{} is running on {}; stop it first".format(
                        p.stem, x.get("device") or "the solo session"
                    ),
                    next="frostline down"
                    + (" --device {}".format(x["device"]) if x.get("device") else ""),
                )
        name = next(
            (
                x["name"]
                for x in host.H.list_apps(host.CFG)
                if Path(x["path"]).resolve() == p.resolve()
            ),
            p.stem,
        )
        old = p.with_name(f".removed-{p.name!s}-{int(os.getpid()):d}")
        os.rename(p, old)
        shutil.rmtree(old, ignore_errors=True)
        for suffix in (".launch.json", ".source.json", ".added.json"):
            p.with_name(p.stem + suffix).unlink(missing_ok=True)
        try:
            p.parent.rmdir() if p.parent != host.H.apps_dir(
                host.CFG
            ) else None  # an emptied apps/<caller>/
        except OSError:
            pass
        return {
            "ok": True,
            "removed": name,
            "path": str(p),
            "note": f"its saved data stays on each device (frostline data clear {name})",
        }


def data(a: DataArgs | argparse.Namespace, host: Host) -> Result:
    """canon4.25 goal 1: the apps' saved data (STATE/appdata/<device>/<bundle id>): list it, or erase one app's (or every app's)
    data on a device, as `xcrun simctl erase` / deleting the app does on the simulator."""
    rows = []
    try:
        devs = sorted(p for p in host.APP_DATA.iterdir() if p.is_dir())
    except OSError:
        devs = []
    for d in devs:
        for st in sorted(
            p for p in d.iterdir() if p.is_dir() and not p.name.startswith(".")
        ):
            info = host.app_data_info(st)
            rows.append(dict(info, device=d.name, bundle_id=st.name))
    if a.action == "list":
        if host.MULTI and not host.USERS.is_admin(
            host.CALLER
        ):  # L4-0228: a member sees their own saved data only
            rows = [
                r
                for r in rows
                if r["device"] == "@" + host.CALLER
                or r["device"].startswith(f"@{host.CALLER}@")
            ]  # the account's default device and its others
        return {"ok": True, "dir": str(host.APP_DATA), "data": rows}
    dev = host.app_data_device()
    if a.all:
        targets = [r for r in rows if r["device"] == dev]
    else:
        if not a.target:
            raise host.Fail(
                "usage", "name the app (its name, bundle id or .app path), or --all"
            )
        bid = a.target
        hit = host._resolve_caller_app(a, a.target)
        if hit:
            info = host.H.app_info(hit)
            if not info or not info["bundle_id"]:
                raise host.Fail("usage", f"cannot read the bundle id of {hit}")
            bid = info["bundle_id"]
        targets = [r for r in rows if r["device"] == dev and r["bundle_id"] == bid]
        if not targets:
            return {
                "ok": True,
                "cleared": [],
                "note": f"no saved data for {bid} on device {dev}",
            }
    s = host.read_session() if host.DEVICE or dev == "default" else None
    live = (
        s
        and s.get("state") not in ("ended", "failed")
        and host.supervisor_alive(s)
        and (s.get("app_data") or {}).get("store")
    )
    out = []
    for r in targets:
        if live and live == r["store"]:
            raise host.Fail(
                "busy",
                "{} is running on device {}; end it first (frostline down)".format(
                    r["bundle_id"], dev
                ),
            )
        out.append(
            dict(
                host.app_data_clear(
                    Path(r["store"]),
                    keychain=host._clear_keychain(a),
                    force=bool(getattr(a, "force", False)),
                ),
                bundle_id=r["bundle_id"],
                device=dev,
            )
        )
    return {"ok": True, "cleared": out}


def _teardown_result(out: Result) -> Result:
    resources = out.get("shutdown_resources")
    if not isinstance(resources, dict):
        resources = {}
    remaining = []
    leftover = out.get("leftover")
    if leftover or resources.get("runtime_stopped") is False:
        remaining.append(
            {
                "kind": "runtime-processes",
                "count": len(leftover) if isinstance(leftover, list) else 0,
            }
        )
    if resources.get("private_mounts") == "remaining":
        remaining.append({"kind": "private-mounts"})
    execs = out.get("execs_stopped")
    for row in execs if isinstance(execs, list) else []:
        if not (row.get("released") or row.get("left_alone")):
            resource = {"kind": "exec"}
            if type(row.get("pid")) is int:
                resource["pid"] = row["pid"]
            remaining.append(resource)
    out["remaining_resources"] = remaining
    if out["ok"]:
        out["teardown"] = "already-stopped" if out.get("already") else "complete"
    else:
        out["teardown"] = "partial" if remaining else "unverified"
        out["error"] = "cleanup-failed"
        out["message"] = (
            "resources remain after teardown: "
            + ", ".join(str(r["kind"]) for r in remaining)
            if remaining
            else "resource cleanup could not be verified"
        )
        out["next"] = "frostline down --wait (retry cleanup), or frostline ps"
    return out


def down(a: DownArgs | argparse.Namespace, host: Host) -> Result:
    if getattr(a, "all", False):
        if (
            getattr(a, "session", None)
            or getattr(a, "started_before", None) is not None
            or getattr(a, "unclaimed", False)
        ):
            raise host.Fail(
                "usage",
                "down --all stops every device of yours; --session names one session (use --device DEV down --session SID)",
            )
        return _down_all(host, a)
    before = getattr(a, "started_before", None)
    if before is not None and not (
        isinstance(before, (int, float))
        and math.isfinite(before)
        and 0 <= before < 1e11
    ):
        raise host.Fail(
            "usage",
            f"--started-before takes a time in seconds since 1970 (got {before!r})",
        )  # REVIEW-1286 F9
    s, pool_epoch = host._pool_down_cancel(a)
    if (s or {}).get("dev_overlay"):
        return _teardown_result(_cmd_down(host, a, s))
    if host.DEVICE == host.BG_DEVICE:
        host._bg_thaw()  # a frozen unit takes no stop signal: its own `down` resumes it first (lab 2 t127)
    else:
        host._bg_release_if_due()  # canon4.15/4.16
    try:
        return _teardown_result(_cmd_down(host, a, s, pool_epoch))
    finally:
        host._bg_hold()  # canon4.16: the hold counts from the user's last down


def _leftover_next(pids: list[int]) -> str:
    return (
        "these processes belong to no live session. Usually they end within a minute of `down`; if they stay: "
        "frostline doctor   (it names them), and kill by exact PID as the service user: kill "
        + " ".join(str(p) for p in pids[:6])
    )


def _wait_gone(
    host: Host,
    prefixes: set[str],
    scan_fn: Callable[[], list[dict[str, Any]]],
    live_fn: Callable[[], list[str]],
    timeout: float = 60.0,
    period: float = 0.25,
) -> tuple[bool, float, list[dict[str, Any]], list[str]]:
    """until no process names one of `prefixes` and live_fn() (device names still live) is empty, or timeout.
    -> (ok, waited_s, left processes, still-live devices)"""
    t0 = host.time.time()
    while True:
        left = [p for p in scan_fn() if p.get("prefix") in prefixes]
        live = live_fn()
        waited = host.time.time() - t0
        if not left and not live:
            return True, round(waited, 2), [], []
        if waited >= timeout:
            return False, round(waited, 2), left, live
        host.time.sleep(period)


def _down_all(host: Host, a: DownArgs | argparse.Namespace) -> Result:
    """tooling lane (audit row 7): `down --all [--wait]`: stop every device of the caller (on a shared box only the caller's
    own; never the runtime's background device), then check that none of their processes is left and report what is"""
    import frostline_sessions as S

    member = (
        host.MULTI
        and not host.GATED
        and host.CALLER
        and not host.USERS.is_admin(host.CALLER)
    )
    withdrawn = host._pool_withdraw_all(
        member
    )  # lab 3 v198 (REVIEW-1266 P1-3): before the snapshot, so no refill starts after it
    # The core answers this child's `ps` as the service user: every device and every leftover on the box. A team account sees
    # what its own `ps` shows (its own devices, no leftover of anyone else's), so the rest is neither stopped nor named.
    team = bool(host.MULTI and host.CALLER)
    mine = [
        r
        for r in S.live(include_internal=False)
        if not member or r.get("owner") == host.CALLER
    ]
    stopped, t0 = [], host.time.time()
    env = dict(os.environ)
    env.pop("FROSTLINE_DEVICE", None)
    for r in mine:
        # down-by-session: each device's down names the session this listing saw, so a session that started on that device
        # after the listing (another agent's `up`, a warm claim) is not stopped by a down --all that never saw it
        argv = (
            [sys.executable, "-B", str(Path(host.entry_file).resolve())]
            + (["--device", r["device"]] if r["device"] else [])
            + [
                "down",
                "--timeout",
                str(a.timeout),
                "--json",
                "--no-refill",
                "--why",
                "down --all",
            ]
            + (["--session", str(r["session"])] if r.get("session") else [])
            + (["--only-unclaimed"] if r.get("state") == "standby" else [])
        )  # REVIEW-1286 F2: a standby claimed since keeps its id: not ours
        try:
            p = host.subprocess.run(
                argv,
                capture_output=True,
                text=True,
                stdin=host.subprocess.DEVNULL,
                env=env,
                timeout=a.timeout + 60,
            )
            try:
                res = json.loads(p.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                res = {"ok": False, "message": (p.stderr or p.stdout)[-300:]}
        except host.subprocess.TimeoutExpired:
            res = {
                "ok": False,
                "error": "timeout",
                "message": "down did not return within %.0f s" % (a.timeout + 60),
            }
        stopped.append(
            {
                "device": r["device"],
                "session": r["session"],
                "app": r["app"],
                "ok": bool(res.get("ok")),
                "down_s": res.get("down_s"),
                "leftover": res.get("leftover") or [],
                "reaped": res.get("reaped") or [],
                **(
                    {"remaining_resources": res["remaining_resources"]}
                    if res.get("remaining_resources")
                    else {}
                ),
                **(
                    {"not_current": True, "current": res.get("current")}
                    if res.get("not_current")
                    else {}
                ),
                **(
                    {"superseded_by": res.get("superseded_by")}
                    if res.get("superseded_by")
                    else {}
                ),
                **({"message": res.get("message")} if not res.get("ok") else {}),
            }
        )
    prefixes = {r["prefix"] for r in mine if r.get("prefix")}
    newer = {
        s["device"] for s in stopped if s.get("not_current") or s.get("superseded_by")
    }
    meant = {(r["device"], r["session"]) for r in mine if r["device"] not in newer}

    # a device counts as still live only while the session this down --all meant is on it (a newer one is not ours to wait for)
    def live_fn() -> list[str]:
        return sorted(
            str(x["device"])
            for x in S.live(include_internal=False)  # noqa: E731
            if (x["device"], x.get("session")) in meant
        )

    if a.wait:
        ok, waited, left, live = _wait_gone(
            host, prefixes, S.scan, live_fn, timeout=a.timeout
        )
    else:
        left, live = [p for p in S.scan() if p.get("prefix") in prefixes], live_fn()
        ok, waited = not left and not live, 0.0
    others = [] if team else S.ps()["leftover"]
    out = {
        "ok": ok and all(s["ok"] for s in stopped),
        "all": True,
        "stopped": stopped,
        "count": len(stopped),
        "still_live": live,
        "left_processes": [
            {k: p[k] for k in ("pid", "comm", "prefix", "age_s")} for p in left
        ][:40],
        "cleanup_verified": bool(ok and a.wait),
        "waited_s": waited,
        "total_s": round(host.time.time() - t0, 1),
        "other_leftover": [line for line in others if line["prefix"] not in prefixes],
    }
    release = getattr(
        host, "_release_stale_stable_roots", None
    )  # a host without it (a test double) releases nothing
    freed = (
        release() if release else []
    )  # the shared stable roots no launch uses go with the devices
    if freed:
        out["stable_views_released"] = freed
    if withdrawn:
        out["refills_withdrawn"] = withdrawn
    started = sorted(newer, key=str)
    if started:
        out["started_meanwhile"] = (
            started  # down-by-session: these devices run a session that began after the listing; left alone
        )
    if not stopped:
        out["note"] = "nothing of yours was up"
    out["teardown"] = "complete"
    out["remaining_resources"] = (
        [{"kind": "device", "device": dev} for dev in live]
        + ([{"kind": "runtime-processes", "count": len(left)}] if left else [])
        + [
            dict(resource, device=row["device"])
            for row in stopped
            for resource in row.get("remaining_resources", [])
        ]
    )
    if not out["ok"]:
        out["teardown"] = "partial" if out["remaining_resources"] else "unverified"
        raise host.Fail(
            "cleanup-failed",
            f"down --all stopped {len(stopped):d} device(s) but {(f'{len(left):d} process(es) are left after {waited:.0f} s' if left else 'still live: {}'.format(', '.join(live)) if live else 'a down failed')!s}",
            next=_leftover_next([p["pid"] for p in left])
            if left
            else "frostline ps   (what is still up)",
            **{k: v for k, v in out.items() if k != "ok"},
        )
    if not a.wait and stopped:
        out["note"] = (
            "add --wait to have the leftover check repeated until nothing is left"
        )
    return out


def _cmd_down(
    host: Host,
    a: DownArgs | argparse.Namespace,
    s: dict | None,
    pool_epoch: int | None = None,
) -> Result:
    by = dict(
        host.stop_requester(getattr(a, "why", None)), addressed=host._down_addressed(a)
    )
    with host._standby_claim_held(s, getattr(a, "timeout", None)) as held:
        if held and s is not None:
            current = host.read_session()
            if current is None or current.get("id") != s["id"]:
                return {
                    "ok": True,
                    "already": True,
                    "session": s["id"],
                    "superseded_by": (current or {}).get("id"),
                }
            s = current
        early, asked = host._down_ask(a, s, by)
    if early is not None:
        return early
    s, stopped_execs, alive_at_down, out_audio = asked
    deadline = host.time.time() + a.timeout
    while host.time.time() < deadline and host.supervisor_alive(s):
        host.time.sleep(0.25)
    if host.supervisor_alive(s):
        # perf-census wishlist: `down --timeout 12` at 12 devices left the teardown going and the next `up` said "already
        # stopping" with nothing to wait on. The stop was asked for and goes on: say so, and what waits for its end.
        dv = f"--device {host.DEVICE} " if host.DEVICE else ""
        raise host.Fail(
            "timeout",
            f"the stop was asked for, but the device is still tearing down after {int(a.timeout):d} s (it goes on by itself)",
            session=s["id"],
            stopping=True,
            teardown="partial",
            remaining_resources=[
                {"kind": "supervisor", "pid": s.get("supervisor_pid")}
            ],
            next=f"frostline {dv}wait --for device-gone --timeout 120   (returns when it is down); or frostline {dv}down --wait --timeout 120",
        )
    # REVIEW-1263 F4: the record read again after the wait may be a NEWER session (this one ended, an `up` waiting on the device
    # lock published its own). Everything below acts on the session this down read first; the newer one is never touched.
    cur = host.read_session()
    superseded = cur.get("id") if cur and cur.get("id") != s["id"] else None
    if cur and not superseded:
        s = cur
    host._drop_launch_secrets(
        s
    )  # canon4.26 goal 2: normally the runner deleted it already
    host._sweep_launch_secrets()  # REVIEW-1561 P1: and any killed launch's payload older than 10 minutes
    if s.get("state") not in ("ended", "failed"):
        host.killrun(s, "KILL")
        s["state"], s["ended"] = "ended", host.time.time()
        with contextlib.suppress(host.Fail):  # the supervisor finished it first
            host.write_session(s, fields=("state", "ended"))
    left, reaped = host.reap_leftovers(
        s
    )  # lab 3 v53 L3-0299: down reaps what the teardown left (exact PIDs)
    waited = None
    if getattr(a, "wait", False) and s.get(
        "prefix"
    ):  # perf-census wishlist: one device, verifiably stopped (as down --all --wait)
        import frostline_sessions as S

        gone, waited, still, _ = _wait_gone(
            host,
            {s["prefix"]},
            S.scan,
            lambda: [],
            timeout=max(1.0, deadline - host.time.time()),
        )
        left = left or [p["pid"] for p in still]
    mldr = [
        p
        for p in os.listdir("/proc")
        if p.isdigit() and host._comm(p) in (b"mldr", b"DisplayHost", b"darlingserver")
    ]
    out = {
        "ok": not left,
        "session": s["id"],
        "state": s.get("state"),
        "down_s": round(host.time.time() - host.T_START, 1),
        "leftover": left,
        "reaped": reaped,
        "darling_procs_on_host": len(mldr),
        "reason": s.get("reason"),
    }
    if superseded:
        out["superseded_by"] = (
            superseded  # the device runs a newer session now; this down left it alone
        )
    out["shutdown_resources"] = host.shutdown_resources(s, left)
    out["ok"] = out["ok"] and out["shutdown_resources"]["cleanup_verified"]
    if waited is not None:
        out["waited_s"], out["processes_left"] = waited, len(left)
    if stopped_execs:
        out["execs_stopped"] = stopped_execs
        out["ok"] = out["ok"] and all(r.get("released") for r in stopped_execs)
    if out_audio:
        out["audio"] = out_audio
    if s.get(
        "doctor"
    ):  # lab 2 wave 1 (H11): every --doctor session ends with its report in RUN/doctor/
        out["doctor"] = host.run_doctor(s)
    try:  # canon4.19 goal 4
        lr = host._learn_services_at_down(s, alive_at_down)
        if lr:
            out["services_learned"] = lr
    except Exception as error:  # noqa: BLE001 - advisory, never fails down
        out["services_learned"] = {"error": repr(error)[:200]}
    host._trace_abort(s)  # lab 4 L4-0143
    if not out["ok"] or s.get("dev_overlay"):
        return out
    try:  # lab 4 L4-0122: an order-record pass that left apps pending starts again (it waits for a quiet host)
        kick = host._cache_reorder_kick()
    except Exception as error:  # noqa: BLE001 - advisory, never fails down
        kick = {"error": repr(error)[:200]}
    if kick:
        out["order_records"] = kick
    try:  # lab 3 v197: the warm pool boots this device's next standby (advisory, never fails down)
        # lab 3 v198 (REVIEW-1266 P1-3): `down --all` asks its children for none
        pool = (
            None
            if getattr(a, "no_refill", False)
            else host._pool_request_refill(s, out, pool_epoch)
        )
        if pool:
            out["warm_pool"] = pool
    except Exception as error:  # noqa: BLE001
        out["warm_pool"] = {"error": repr(error)[:200]}
    return out


def relaunch(a: RelaunchArgs | argparse.Namespace, host: Host) -> Result:
    """canon4.6 (P70): native app relaunch inside the running launch. The DNS-SD daemon, the prefix
    and the caches stay up; the runner kills the app by its exact PID, then starts darlingserver and the DisplayHost chain
    (FrontBoard host, daemons, app) again on a fresh frames/ (the previous one is kept as frames.g<N>). The app data container is kept,
    as when an app is relaunched on a device. Also works within 60 s after the app died on its own."""
    if (
        getattr(a, "keychain", False)
        or getattr(a, "keep_keychain", False)
        or getattr(a, "force", False)
    ) and not getattr(a, "clear_state", False):
        raise host.Fail(
            "usage", "--keychain / --keep-keychain / --force go with --clear-state"
        )
    s = host.live_session(need_ready=False)
    if s.get("dev_overlay"):
        raise host.Fail(
            "unsupported", "an overlay requires a fresh local up for every launch"
        )
    if s.get("state") not in ("ready", "relaunching") or not s.get("app_run"):
        raise host.Fail(
            "no-session",
            "session is {}, not ready".format(s.get("state")),
            state=s.get("state"),
        )
    if "norelaunch" in (s.get("variant") or "").split("+"):
        raise host.Fail(
            "unsupported",
            "this session runs variant norelaunch (no P70 generations)",
            next="frostline down; frostline up APP",
        )
    if (
        s.get("bound_end")
        and s["bound_end"] - host.time.time() < host.RELAUNCH_MIN_REMAINING_S
    ):
        raise host.Fail(
            "session",
            "the launch ends in %.0f s, too soon to relaunch"
            % (s["bound_end"] - host.time.time()),
            next="frostline down; frostline up APP --minutes 30",
        )
    host.expire_rows(s)
    app_run, fr = Path(s["app_run"]), host.frames(s)
    lock_fd = os.open(host.STATE / "relaunch.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        raise host.Fail(
            "busy",
            "Another relaunch of this app is in progress. Wait for it to finish (a few seconds), then try again.",
            next="frostline wait-stable",
        ) from None  # L4-0247
    run = _RelaunchRun(s=s, fr=fr)
    try:
        with _relaunch_state_restored(host, run):
            if getattr(a, "app_only", False):  # lab 4 L4-0141
                return _relaunch_app_only(host, s, a, app_run, fr, run)
            return _relaunch(host, s, a, app_run, fr, run)
    finally:
        os.close(lock_fd)


# W2-observe soak (lab 6, 3 of 84): a relaunch killed at its caller's deadline left the record `relaunching` for good, and
# the resident refuses every control call while it says so. Until the device worker applies GEN_READY itself (machine.py,
# the Go relaunch port), the command settles the record on every way out (REVIEW-1586 r1/r2), and its own waits fit
# inside the caller's limit.
RELAUNCH_CLEANUP_S = 3.0  # what a stopped relaunch keeps of the caller's limit to settle the record (the runner's SIGKILL comes 2 s after SIGINT)
RELAUNCH_COUNTERS = ("plan", "text", "context")


class _RelaunchRun:
    """what this relaunch did so far, for the settle on its way out: the relaunch_t0 it wrote, its request file, the app
    and generation it started from"""

    def __init__(self, s: dict, fr: Path) -> None:
        self.s, self.fr = s, fr
        self.t0: float | None = None
        self.req: Path | None = None
        self.old: int | None = None
        self.gen: int | None = None
        self.app_only = False
        self.phase: dict = {}
        self.taken: bool | None = (
            None  # the first withdraw-or-take verdict; a settle retry reuses it
        )


def _taken(req: Path) -> bool:
    """whether the runner took this request. Withdraws it when it did not: the runner's take is a rename too, so exactly
    one side wins. A request that is neither pending nor taken was never written (or was withdrawn already)."""
    try:
        os.rename(req, req.with_suffix(".withdrawn"))
    except FileNotFoundError:
        return req.with_suffix(".taken").exists()
    return False


def _settle_relaunch(host: Host, run: _RelaunchRun) -> str | None:
    """The record this relaunch marked `relaunching` and did not finish (REVIEW-1586 B1/B2):
    - its request withdrawn, or never written: `ready`, or `failed` when the supervisor is gone;
    - its request taken by the runner: `ready` with the new generation only when a new app process is alive; else it stays
      `relaunching` with `relaunch_abandoned`, which the readers report with `next: frostline relaunch` (or `down`).
    Written only over this call's own record (state and relaunch_t0 unchanged since it wrote them)."""
    if run.t0 is None:
        return None
    cur = host.read_session_raw()
    if not cur or cur.get("state") != "relaunching" or cur.get("relaunch_t0") != run.t0:
        return None
    expect = {"state": "relaunching", "relaunch_t0": run.t0}
    if run.taken is None:
        run.taken = run.req is not None and _taken(run.req)
    alive = host.supervisor_alive(cur)
    if not run.taken or not alive:
        host.write_session(
            dict(cur, state="ready" if alive else "failed"),
            fields=("state",),
            expect=expect,
        )
        return "ready" if alive else "failed"
    new = host.app_pid(run.s)
    if new not in (None, run.old):
        fields = {"state": "ready"}
        if not run.app_only:
            fields["generation"] = host._generation(run.fr)
        for name in RELAUNCH_COUNTERS if not run.app_only else ("text", "context"):
            with contextlib.suppress(OSError):
                host.counter_path(run.s, name).unlink()
        host.write_session(dict(cur, **fields), fields=tuple(fields), expect=expect)
        return "ready"
    abandoned = {
        "t0": run.t0,
        "phase": dict(run.phase),
        "at": round(host.time.time(), 3),
    }
    host.write_session(
        dict(cur, relaunch_abandoned=abandoned),
        fields=("relaunch_abandoned",),
        expect=expect,
    )
    return "abandoned"


class _RelaunchStopped(BaseException):
    """SIGTERM while a relaunch runs: unwinds like SIGINT so the record is settled before the process ends"""


_STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM)
_HELD_SIGNALS: list[int] = []


def _hold_signal(signum: int, frame: object) -> None:
    _HELD_SIGNALS.append(signum)


def _settle_shielded(host: Host, run: _RelaunchRun) -> str | None:
    """_settle_relaunch with SIGINT and SIGTERM held (recorded, not raised) while it runs; returns its outcome. A signal
    already pending when the shield goes up still raises at the next bytecode; the settle then starts again, so a second
    signal never skips it (REVIEW-1586 S1). The settle only writes over its own unchanged record and remembers whether the
    runner took the request, so running it again is harmless. The caller is stopping already: a held signal is dropped."""
    for _ in range(4):
        previous: dict[int, Any] = {}
        try:
            with contextlib.suppress(ValueError):  # not the main thread: no shield
                previous = {n: signal.getsignal(n) for n in _STOP_SIGNALS}
                for n in _STOP_SIGNALS:
                    signal.signal(n, _hold_signal)
            return _settle_relaunch(host, run)
        except (KeyboardInterrupt, _RelaunchStopped):
            continue
        finally:
            for n, handler in previous.items():
                signal.signal(n, handler)
            _HELD_SIGNALS.clear()
    return None


@contextlib.contextmanager
def _relaunch_state_restored(host: Host, run: _RelaunchRun):  # noqa: ANN202
    def stop(signum: int, frame: object) -> None:
        raise _RelaunchStopped(signum)

    try:
        previous = signal.signal(signal.SIGTERM, stop)
    except ValueError:  # not the main thread
        previous = None
    try:
        yield
    finally:
        try:
            _settle_shielded(host, run)
        finally:
            if previous is not None:
                signal.signal(signal.SIGTERM, previous)


def _relaunch_budget_end(
    host: Host, a: RelaunchArgs | argparse.Namespace
) -> float | None:
    """the wall time this relaunch's waits must end by, less the cleanup margin: the limit main() armed (the caller's
    --deadline, or a run session's smaller limit), else the caller's --deadline from the command's start; None without one"""
    try:
        armed = host.G.armed_end()
        if isinstance(armed, (int, float)):
            return float(armed) - RELAUNCH_CLEANUP_S
        limit = host.G.limit_s(a, host.session_time_scale())
        start = host.T_START
    except Exception:  # noqa: BLE001 - no caller limit
        return None
    if not isinstance(limit, (int, float)) or not isinstance(start, (int, float)):
        return None
    return float(start) + max(0.0, float(limit) - RELAUNCH_CLEANUP_S)


def _until(end: float | None, deadline: float) -> float:
    return deadline if end is None else min(deadline, end)


def _left(host: Host, end: float | None, cap: float) -> float:
    return cap if end is None else max(0.0, min(cap, end - host.time.time()))


def _past(host: Host, end: float | None) -> bool:
    return end is not None and host.time.time() >= end


BUDGET_MSG = "the relaunch did not finish within the caller's time limit"
ABANDONED_NEXT = "frostline relaunch   (or frostline down)"


def _settled_fail(
    host: Host, run: _RelaunchRun, kind: str, msg: str, phase: dict, out: dict
) -> Never:
    """settle the record, then fail with words that match what the settle left (REVIEW-1586 S5)"""
    outcome = _settle_shielded(host, run)
    if outcome == "abandoned":
        raise host.Fail(
            kind,
            msg
            + "; the runner is still switching generations and nothing confirmed the new one",
            phases=phase,
            next=ABANDONED_NEXT,
            **{k: v for k, v in out.items() if k != "next"},
        )
    if msg == BUDGET_MSG:
        msg += "; the session state was restored"
    raise host.Fail(kind, msg, phases=phase, **out)


SESSION_CHANGED_MSG = "the session changed during the relaunch (a down or a new launch); the relaunch was not recorded"


def _record_relaunch(host: Host, cur: dict, fields: tuple[str, ...], t0: float) -> None:
    """the finished relaunch's record, written only over this relaunch's own `relaunching` record: a `down` that started
    meanwhile is never put back to `ready` (REVIEW-1586 r2)"""
    if not host.write_session(
        cur, fields=fields, expect={"state": "relaunching", "relaunch_t0": t0}
    ):
        raise host.Fail("session", SESSION_CHANGED_MSG, next="frostline status")


def _relaunch(
    host: Host,
    s: dict,
    a: RelaunchArgs | argparse.Namespace,
    app_run: Path,
    fr: Path,
    run: _RelaunchRun,
) -> Result:
    gen = host._generation(fr)
    old = host.app_pid(s)
    t0 = host.time.time()
    end = _relaunch_budget_end(host, a)
    # lab 4 L4-0140: restage (and refuse) before the session is marked relaunching
    staged = host._relaunch_stage(s, a) if getattr(a, "app", None) else None
    cfd, ctl = host.control_dir(
        app_run
    )  # lab 3 v163: requests go to the host-owned control folder, never to the run folder
    os.close(cfd)
    cur = host.read_session() or s
    run.t0, run.old, run.gen = (
        t0,
        old,
        gen,
    )  # before the mark: a stop right after it still settles it
    cur.update(state="relaunching", relaunch_t0=t0, relaunch_abandoned=None)
    host.write_session(cur, fields=("state", "relaunch_t0", "relaunch_abandoned"))
    req = ctl / (f"frostline-relaunch-{int(gen + 1):d}.req")
    body = {
        "t": t0,
        "from_pid": old,
        "generation": gen + 1,
        "clear_state": bool(getattr(a, "clear_state", False)),
    }
    if staged:  # lab 2 C55: the next app on the same device; lab 4 L4-0140: restaged, verified, never ignored
        body.update(
            app=staged["app"],
            app_dir=staged["dir"],
            receipt_sha256=staged["receipt_sha256"],
        )
    # canon4.8 H10 (P79): reset only some application-home paths to the launch-time seed, or start from a prepared tree
    reset = list(getattr(a, "reset", None) or [])
    if (
        not body["clear_state"]
        and not getattr(a, "state_from", None)
        and not getattr(a, "keep_all_state", False)
    ):
        reset = sorted(set(reset) | set(host.RELAUNCH_DEFAULT_RESET))
    if reset:
        body["reset"] = reset
    state_from = getattr(a, "state_from", None)
    if state_from:
        body["state_from"] = str(Path(state_from).resolve())
    cleared_data = None
    if body["clear_state"] and (s.get("app_data") or {}).get(
        "store"
    ):  # canon4.25 goal 1: the saved copy goes too
        cleared_data = host.app_data_clear(
            Path(s["app_data"]["store"]),
            keychain=host._clear_keychain(a),
            force=bool(getattr(a, "force", False)),
        )
    phase: dict = run.phase
    cfd, ctl = host.control_dir(app_run)
    run.req = req  # before the write: a request that was never written is told apart by its missing .taken
    try:
        host.control_write(cfd, req.name, body)
    finally:
        os.close(cfd)
    out = {
        "generation": gen + 1,
        "from_pid": old,
        "clear_state": bool(getattr(a, "clear_state", False)),
        "reset": body.get("reset", []),
        "state_from": body.get("state_from"),
    }
    if cleared_data is not None:
        out["app_data"] = cleared_data
    if staged:
        out["stage"] = staged["stats"]
        phase["stage_s"] = staged["stats"]["seconds"]

    def fail(kind: str, msg: str) -> Never:
        _settled_fail(host, run, kind, msg, phase, out)

    archive = fr.parent / (f"frames.g{int(gen):d}")
    deadline = _until(end, t0 + 40)
    while host.time.time() < deadline:
        if "request_taken" not in phase and req.with_suffix(".taken").exists():
            phase["request_taken"] = round(host.time.time() - t0, 2)
        if (
            old
            and "app_exit" not in phase
            and not os.path.exists(f"/proc/{int(old):d}")
        ):
            phase["app_exit"] = round(host.time.time() - t0, 2)
        if archive.exists():
            phase["frames_archived"] = round(host.time.time() - t0, 2)
            break
        if not host.supervisor_alive(s):
            fail("gone", "the session ended during the relaunch")
        host.time.sleep(0.05)
    else:
        fail(
            "timeout",
            BUDGET_MSG
            if _past(host, end)
            else "the runner did not take the relaunch request within 40 s (is this a canon4.6 launch?)",
        )
    # the new generation: fresh frames/, so the input/text channels restart at 1 and the context id is re-read
    for name in ("plan", "text", "context"):
        try:
            host.counter_path(s, name).unlink()
        except OSError:
            pass
    new = None
    deadline = _until(end, host.time.time() + 30)
    while host.time.time() < deadline and new is None:
        if "displayhost" not in phase and (fr / "provider-stage-pid.txt").exists():
            phase["displayhost"] = round(host.time.time() - t0, 2)
        new = host._new_app(s, old, 0.1)
    if new is None:
        # the runner starts a relaunched generation that dies early once more (P70 auto-retry): a further frames switch
        new = host._new_app(s, old, _left(host, end, 90))
        phase["auto_retry"] = host._generation(fr) > gen + 1
        if new is None:
            fail(
                "timeout" if _past(host, end) else "launch-failed",
                BUDGET_MSG
                if _past(host, end)
                else "no new app process within 120 s of the frames switch",
            )
    phase["app_spawn"] = round(host.time.time() - t0, 2)
    out["pid"] = new
    first = None
    watch = (
        host.HomeWatch(s, 0.5)
        if host.fixture(s) and not body.get("app")
        else host.ReadyWatch(s, grace=30.0, from_end=True)
    )  # canon4.11 H13; lab 2 C55: --app = any app
    deadline = _until(end, host.time.time() + a.timeout)
    until_first = getattr(a, "until", None) == "first-ui" and isinstance(
        watch, host.ReadyWatch
    )  # lab 4 L4-0140 (build stream rung 2, ask 2)
    while (
        (
            host.time.time() < deadline
            or isinstance(watch, host.ReadyWatch)
            and watch.deferred_candidate is not None
            and not _past(host, end)
        )
        and watch.ready() is None
        and not (until_first and watch.first_ui)
    ):
        if first is None and host.frame_bytes(s):
            first = phase["framebuffer"] = round(host.time.time() - t0, 2)
        if until_first:
            if watch.poll_first():
                break
        else:
            watch.poll()
        if not host.app_pid(s):
            if phase.get("auto_retry_home"):
                fail("gone", "the relaunched app exited twice")
            nxt = host._new_app(
                s, new, _left(host, end, 90)
            )  # P70 auto-retry of an early death
            if nxt is None:
                fail("gone", "the relaunched app exited")
            phase["auto_retry_home"] = round(host.time.time() - t0, 2)
            new = out["pid"] = nxt
            watch = (
                host.HomeWatch(s, 0.5)
                if host.fixture(s)
                else host.ReadyWatch(s, grace=30.0, from_end=True)
            )
            first = None
        # flow-speed r1: ReadyWatch's own interval (POLL_FAST_S while only the marker is awaited, as `up` polls), else 0.25 s
        host.time.sleep(
            0.05
            if until_first
            else watch.interval()
            if hasattr(watch, "interval")
            else 0.25
        )
    if watch.ready() is None and not (until_first and watch.first_ui):
        fail(
            "timeout",
            BUDGET_MSG
            if _past(host, end)
            else f"home not ready within {a.timeout:.0f} s of the relaunch",
        )
    if (
        until_first and watch.ready() is None
    ):  # L4-0140: return at the first UI frame; `frostline wait-stable` for the rest
        return host._relaunch_done(
            s,
            a,
            fr,
            old,
            new,
            t0,
            phase,
            out,
            watch,
            watch.first_ui,
            staged,
            until="first-ui",
        )
    home = watch.ready()
    ctx = None
    ctx_end = host.time.time() + _left(
        host, end, 10
    )  # REVIEW-1586 S2: inside the caller's limit
    while True:
        ctx = host.context_id(fr)
        if ctx or host.time.time() >= ctx_end:
            break
        host.time.sleep(0.25)
    phase.update(home=round(home - t0, 2))
    if isinstance(
        watch, host.ReadyWatch
    ):  # canon4.11 (lab 4 L4-0043): explicit observations, no backdating
        phase.update(
            first_ui_s=round(watch.first_ui - t0, 2) if watch.first_ui else None,
            ready_by=watch.by,
            stable_ready_s=round(watch.ready() - t0, 2) if watch.ready() else None,
            ready_frame=watch.frame_wait,
        )
        if watch.ready_wait_ms is not None:
            phase["ready_wait_ms"] = watch.ready_wait_ms
            if watch.reason:
                phase["ready_reason"] = watch.reason
    rec = {
        "generation": host._generation(fr),
        "t0": t0,
        "relaunch_s": round(home - t0, 2),
        "phases": phase,
        "pid": new,
        "clear_state": out["clear_state"],
        "home_by": "tree"
        if watch.tree and (not watch.pixel or watch.tree <= watch.pixel)
        else "pixel",
    }
    rec.update(
        {key: phase[key] for key in ("ready_wait_ms", "ready_reason") if key in phase}
    )
    cur = host.read_session() or s
    cur.update(
        state="ready",
        generation=host._generation(fr),
        context=ctx or cur.get("context"),
    )
    cur["relaunches"] = [*cur.get("relaunches", []), rec][-20:]
    _record_relaunch(host, cur, ("state", "generation", "context", "relaunches"), t0)
    host.counter_set(cur, "reload", home)
    if ctx:
        host.counter_set(cur, "context", ctx)
    with open(Path(s["run"]) / "relaunches.jsonl", "a") as f:
        f.write(json.dumps(rec) + "\n")
    extra = host._relaunch_after(s, staged) if staged else {}
    return dict(
        rec,
        ok=True,
        from_pid=old,
        context=ctx,
        **extra,
        kind="native relaunch (app, DisplayHost chain and darlingserver re-spawned; DNS-SD, prefix and caches kept)",
    )


def _relaunch_app_only(
    host: Host,
    s: dict,
    a: RelaunchArgs | argparse.Namespace,
    app_run: Path,
    fr: Path,
    run: _RelaunchRun,
) -> Result:
    """lab 4 L4-0141 (build stream ask 3): `relaunch [--app PATH] --app-only`. The runner verifies the restaged build, writes
    frames/app-only.req and kills the app by its exact PID; DisplayHost retires the old scene and leases and spawns the app again
    in the same generation (a new scene client for the same bundle id). No frames archive, no new darlingserver, DisplayHost or
    jobs. Refused (the reason, and `next`) when the build needs a full relaunch."""
    gen, old, t0 = host._generation(fr), host.app_pid(s), host.time.time()
    end = _relaunch_budget_end(host, a)
    staged = host._relaunch_stage(s, a, app_only_frames=fr)
    old_done = None
    try:
        old_done = json.loads((fr / "app-only.done").read_text()).get("cycle")
    except (OSError, ValueError):
        pass
    watch = host.ReadyWatch(
        s, grace=30.0, from_end=True, previous_context=host.context_id(fr)
    )
    watch._find()  # the milestone offset before the new app writes any
    cfd, ctl = host.control_dir(
        app_run
    )  # lab 3 v163: the host-owned control folder (refused before the session changes)
    cur = host.read_session() or s
    run.t0, run.old, run.gen = (
        t0,
        old,
        gen,
    )  # before the mark: a stop right after it still settles it
    cur.update(state="relaunching", relaunch_t0=t0, relaunch_abandoned=None)
    host.write_session(cur, fields=("state", "relaunch_t0", "relaunch_abandoned"))
    n = 1 + sum(1 for _ in ctl.glob(f"frostline-relaunch-{int(gen):d}-ao*"))
    req = ctl / (f"frostline-relaunch-{int(gen):d}-ao{int(n):04d}.req")
    body = {"t": t0, "from_pid": old, "generation": gen, "app_only": True}
    if staged:
        body.update(
            app=staged["app"],
            app_dir=staged["dir"],
            receipt_sha256=staged["receipt_sha256"],
        )
    run.req, run.app_only = req, True
    try:
        host.control_write(cfd, req.name, body)
    finally:
        os.close(cfd)
    phase: dict = run.phase
    if staged:
        phase["stage_s"] = staged["stats"]["seconds"]
    out = {"generation": gen, "from_pid": old, "app_only": True, "request": req.name}
    if staged:
        out["stage"] = staged["stats"]

    def fail(kind: str, msg: str) -> Never:
        _settled_fail(host, run, kind, msg, phase, out)

    new, deadline = None, _until(end, t0 + 30)
    while host.time.time() < deadline and new is None:
        if "request_taken" not in phase and req.with_suffix(".taken").exists():
            phase["request_taken"] = round(host.time.time() - t0, 3)
        if (
            old
            and "app_exit" not in phase
            and not os.path.exists(f"/proc/{int(old):d}")
        ):
            phase["app_exit"] = round(host.time.time() - t0, 3)
        try:
            done = json.loads((fr / "app-only.done").read_text())
        except (OSError, ValueError):
            done = {}
        if done.get("cycle") != old_done and done.get("old") == old and done.get("new"):
            new = int(done["new"])
            phase["app_spawn"] = round(host.time.time() - t0, 3)
            phase["replace_us"] = done.get("replace_us")
            out["cycle"] = done.get("cycle")
            break
        if host._generation(fr) != gen:
            fail(
                "error",
                "the runner ran a full relaunch instead (its reason is in the app stderr: frostline-app-only); see status",
            )
        if not host.supervisor_alive(s):
            fail("gone", "the session ended during the relaunch")
        host.time.sleep(0.01)
    if new is None:
        fail(
            "timeout",
            BUDGET_MSG
            if _past(host, end)
            else "DisplayHost did not replace the app within 30 s",
        )
    out["pid"] = new
    for name in (
        "text",
        "context",
    ):  # the new observer's text channel starts at 1; the new scene has another context id
        try:
            host.counter_path(s, name).unlink()
        except OSError:
            pass
    until_first = getattr(a, "until", None) == "first-ui"
    deadline = _until(end, host.time.time() + a.timeout)
    while (
        (
            host.time.time() < deadline
            or watch.deferred_candidate is not None
            and not _past(host, end)
        )
        and watch.ready() is None
        and not (until_first and watch.first_ui)
    ):
        if until_first:
            if watch.poll_first():
                break
        else:
            watch.poll()
        if not host.app_pid(s):
            fail("gone", "the replaced app exited")
        host.time.sleep(
            0.02 if until_first else watch.interval()
        )  # flow-speed r1: as `up` polls
    if watch.first_ui is None and watch.ready() is None:
        fail(
            "timeout",
            BUDGET_MSG
            if _past(host, end)
            else f"no first UI within {a.timeout:.0f} s of the app-only relaunch",
        )
    phase["first_ui_s"] = round(watch.first_ui - t0, 3) if watch.first_ui else None
    if not until_first:
        phase.update(
            ready_by=watch.by,
            stable_ready_s=round(watch.ready() - t0, 3) if watch.ready() else None,
            ready_frame=watch.frame_wait,
        )
        if watch.ready_wait_ms is not None:
            phase["ready_wait_ms"] = watch.ready_wait_ms
            if watch.reason:
                phase["ready_reason"] = watch.reason
    rec = {
        "generation": gen,
        "t0": t0,
        "app_only": True,
        "phases": phase,
        "pid": new,
        "cycle": out.get("cycle"),
        "relaunch_s": phase["first_ui_s"]
        if until_first
        else phase.get("stable_ready_s"),
        "until": "first-ui" if until_first else "ready",
    }
    rec.update(
        {key: phase[key] for key in ("ready_wait_ms", "ready_reason") if key in phase}
    )
    cur = host.read_session() or s
    cur.update(state="ready", generation=gen)
    ctx = host.context_id(fr)
    if ctx:
        cur["context"] = ctx
    cur["relaunches"] = [*cur.get("relaunches", []), rec][-20:]
    _record_relaunch(host, cur, ("state", "generation", "context", "relaunches"), t0)
    if ctx:
        host.counter_set(cur, "context", ctx)
    with open(Path(s["run"]) / "relaunches.jsonl", "a") as f:
        f.write(json.dumps(rec) + "\n")
    extra = host._relaunch_after(s, staged) if staged else {}
    return dict(
        rec,
        ok=True,
        from_pid=old,
        context=ctx,
        **extra,
        kind="app-only relaunch (the app process replaced; DisplayHost, the FrontBoard host, the generation's jobs and darlingserver kept)",
    )


class TestPixels:
    """active-density r7: XCTest UI tests take screenshots and compare pixels inside the device (testmanagerd reads
    /frames/display.rgba), so DisplayHost must draw every frame while this iteration's own device runs. The lease is taken by
    poll() on THIS iteration's own session, as soon as that session has its frames (a no_wait `up` writes the session as
    `booting` without them; the supervisor adds `frames` when the runner has made the prefix): a session another command left
    up, or none, is not the test's. The lease does not wait for the first frame. close() before the device goes down."""

    __test__ = False

    def __init__(self, host: Host, cfg: dict, iname: str) -> None:
        self.host, self.iname = host, iname
        self.wanted = bool(cfg.get("ui_target"))
        self.stack = contextlib.ExitStack()
        self.held = False

    def poll(self) -> bool:
        if self.held or not self.wanted:
            return self.held
        own = self.host.read_session() or {}
        if own.get("id") == self.iname and own.get("frames"):
            self.stack.enter_context(self.host.pixel_lease(own, fresh=False))
            self.held = True
        return self.held

    def close(self) -> None:
        self.stack.close()
        self.held = False


def run_test(a: TestArgs | argparse.Namespace, host: Host) -> Result:
    import frostline_test as ft

    if getattr(a, "list", False):
        return _cmd_test(host, a, None, ft, None)
    import frostline_exec as FX

    name = a.name or host.time.strftime("test-%Y%m%dT%H%M%S", host.time.gmtime())
    if not re.fullmatch(r"[0-9A-Za-z.-]+", name):
        raise host.Fail("usage", "name must match [0-9A-Za-z.-]+")
    out = host.RUNS / (name + ".test")
    host.RUNS.mkdir(parents=True, exist_ok=True)
    with host.path_lock(out):
        return _cmd_test(host, a, out, ft, FX)


def _cmd_test(
    host: Host,
    a: TestArgs | argparse.Namespace,
    out: Path | None,
    ft: ModuleType,
    FX: ModuleType | None,
) -> Result:
    """canon4.9 H11: run an XCTest bundle (xcodebuild test-without-building emulation, lab 3 verdict24). Each iteration is
    one frostline session whose DisplayHost child is the test host app (hosted bundle) or the xctest agent (logic
    bundle); after a crash or hang the next iteration skips every test that already started (xcodebuild-style relaunch).
    Writes RUN/summary.json and JUnit XML."""
    if (
        getattr(a, "keychain", False)
        or getattr(a, "keep_keychain", False)
        or getattr(a, "force", False)
    ) and not getattr(a, "clear_state", False):
        raise host.Fail(
            "usage", "--keychain / --keep-keychain / --force go with --clear-state"
        )
    if (
        host.INSTALLED and not getattr(a, "list", False)
    ):  # canon4.16 (lab 3 v36): without the user's Xcode XCTest files the launcher had no additions-xct (KeyError); C155: --list needs none
        try:
            derived = (
                json.loads((host.R / "machine.json").read_text()).get("derived") or {}
            )
        except (OSError, ValueError):
            derived = {}
        if "additions-xct" not in derived:
            raise host.Fail(
                "usage",
                "frostline test needs your Xcode's XCTest files on this machine (Xcode 26.6 or later, e.g. 27.2)",
                why="They come from your Mac (Apple files are never in the kit).",
                next="frostline setup --derive --xctest-platform /path/to/Xcode.app   (copied from a Mac; its "
                "iPhoneSimulator.platform or that platform's Developer folder also work)",
            )
    assert a.target is not None
    src = Path(a.target).absolute()
    xr = Path(a.xctestrun).absolute() if a.xctestrun else None
    for want in [
        x for x in (src, xr) if x is not None
    ]:  # canon4.17: the CLI runs as the service user (installed kit)
        bad = host._unreadable_below(
            want
        )  # lab 3 v58 (L3-0321): every file below, not only the top (a 0600 Core Data file failed the copy)
        if bad:
            import getpass

            raise host.Fail(
                "usage",
                f"{want} is not readable by the {getpass.getuser()} user that runs Frostline ({bad})",
                why="frostline runs as its service user; every file of the test products must be readable by it.",
                next=f"chmod -R a+rX {want}   (or run it through the frostline command, which stages a copy)",
            )
        if not os.access(
            want, os.R_OK
        ):  # was a bare PermissionError (MEASURED: products in a 0750 home directory)
            import getpass

            raise host.Fail(
                "usage",
                f"{want} is not readable by the {getpass.getuser()} user that runs Frostline",
                why="frostline runs as its service user; test products in your home directory are private to you.",
                next=f"cp -r {want} /var/tmp/ && frostline test /var/tmp/{want.name}   (or chmod -R a+rX the folder)",
            )
    if xr is None:
        found = sorted(
            p
            for p in (src if src.is_dir() else src.parent).glob("*.xctestrun")
            if not p.name.startswith("._")
        )  # AppleDouble
        if len(found) != 1:
            raise host.Fail(
                "usage",
                f"pass --xctestrun FILE (found {len(found):d} .xctestrun files next to {src!s})",
            )
        xr = found[0]
    if getattr(
        a, "list", False
    ):  # lab 2 C155: static listing, no device and no Apple files needed
        try:
            return dict(ok=True, cmd="test", **ft.list_tests(xr, a.target_name))
        except (ft.TestProductError, OSError, KeyError, TypeError) as e:
            raise host.Fail("usage", f"cannot list the tests: {e}") from e
    try:
        recipe = json.loads((host.CANON / "core.json").read_text())
        pick = (recipe.get("additions_xct") or {}).get("path")
        platform = (
            Path(pick.replace("${STATE}", str(host.R))) / "resources" if pick else None
        )
        d, cfg = ft.prepare(xr, a.target_name, platform=platform)
    except (ValueError, OSError, KeyError, TypeError) as e:
        raise host.Fail("usage", str(e)) from e
    receipt = json.loads((d / "receipt.json").read_text())
    dev = (
        host._test_device()
    )  # lab 3 v58 (L3-0321): its own device when another session is live
    assert FX is not None
    # lab 3 v58 (L3-0317): the products (at their original path when the client staged them) and every directory compiled into
    # their binaries are shown at their own path inside the device, as on the Mac simulator
    aliases = [
        tuple(x.split("=", 1))
        for x in (getattr(a, "path_alias", None) or [])
        if "=" in x
    ]
    try:
        same = (
            []
            if getattr(a, "no_same_path", False)
            else FX.same_path_specs(
                xr.parent,
                xr.parent,
                aliases,
                getattr(a, "same_path", None) or [],
                scan=[d / "expanded"],
            )
        )
    except FX.ExecError as e:  # lab 3 v62 (L3-0338): a --same-path the service user cannot read is refused, not dropped
        if not getattr(a, "keep_products", False):
            shutil.rmtree(d, ignore_errors=True)
        raise host.Fail(
            "usage",
            str(e),
            why="frostline runs as its service user; a --same-path directory must be readable by it.",
            next="chmod o+x every parent and chmod -R a+rX the folder, or copy it under /var/tmp and pass "
            "--same-path COPY=ORIGINAL_PATH",
        ) from e
    assert out is not None
    name = out.stem
    ft.prepare_evidence_run(out, host.CALLER, getattr(a, "replace", False), host.Fail)
    evidence_dir = getattr(a, "evidence_dir", None)
    evidence_out = Path(evidence_dir) if evidence_dir and host.OUTS else out
    if host.OUTS is not None and evidence_out != out:
        host.OUTS.map[str(out)] = str(evidence_out)
    skip = out / "skip.txt"

    skip.write_text("".join(x + "\n" for x in cfg.get("skip_identifiers") or []))
    log = open(out / "test.log", "a")

    def note(m: str) -> None:
        log.write("{} {}\n".format(host.time.strftime("%H:%M:%S"), m))
        log.flush()

    note(
        "prepared {} target={} mode={} input={} device={} same_paths={}".format(
            xr,
            cfg["blueprint"],
            cfg["mode"],
            d,
            dev or host.DEVICE or "solo",
            " ".join(same) or "-",
        )
    )
    # canon4.33 L4-0184: a clean-state launch on the test path (the UI-test target app). The XCTest run is ephemeral, so this
    # clears the host app's saved data on this device (a prior `up` of the same bundle) before the target launches fresh.
    if getattr(a, "clear_state", False):
        cleared = host.app_data_clear(
            host.app_data_store(receipt["bundle_id"], dev or host.app_data_device()),
            keychain=host._clear_keychain(a),
            force=bool(getattr(a, "force", False)),
        )
        note(f"clear-state {json.dumps(cleared)}")
    iterations, t_start = [], host.time.time()
    st_seen_all = set()  # lab 3 v62 (L3-0337): Swift Testing tests seen in any iteration (relaunch progress)
    retries = max(0, getattr(a, "no_progress_retries", 2))
    # lab 2 C173 (t63, ported to 4.34 in t64): a long bundle runs in sessions of a few tests, each sized to end before the session's
    # bound (--minutes), instead of one session cut at the bound (the test running then was lost; MEASURED: Wikipedia
    # ArticleControls, 25 UI tests, ~1 h 45 min, one command 23/1/1 in 3 sessions). --max-tests-per-session N = N tests per session;
    # auto = 7 for the first session, then sized from the per-test time measured so far (75% of the bound, at most double). Each
    # session's selection is the next not-yet-started tests of the bundle's static list (the .xctestrun's own selection kept); the
    # sessions merge into the one summary and JUnit file, as relaunches always did. Unset = one session, as before.
    plan = host._test_session_plan(a, ft, xr, cfg, skip, note)
    chunk = None
    for i in range(a.max_iterations + (plan["limit"] if plan else 0)):
        iname = name if i == 0 else f"{name!s}-r{int(i):d}"
        if plan:
            chunk = host._test_session_chunk(plan, skip, note)
            if not chunk:
                break
        c = ft.configure(
            dict(cfg, only_identifiers=chunk) if chunk else cfg, skip, a.test_timeout
        )
        cpath = out / (f"config-{int(i):d}.json")
        cpath.write_text(json.dumps(c, indent=1) + "\n")
        t0 = host.time.time()
        host._launch_up(
            argparse.Namespace(
                name=iname,
                ui_test=bool(cfg.get("ui_target")),
                minutes=a.minutes,
                variant=a.variant or "",
                timeout=60,
                no_wait=True,
                app=None,
                language=getattr(a, "language", None),
                locale=getattr(a, "locale", None),  # lab 4 t92
                device_type=getattr(a, "device_type", None),  # device-sizes step 1
                **{
                    d: getattr(a, d, None) for _, d in host.DEVICE_SETTING_FLAGS
                },  # lab 2 C188
                ui_timeout=60,
                doctor=False,
                sigtrace=False,
                cpus=getattr(a, "cpus", None),
                slots=getattr(a, "slots", None),
                time_scale=getattr(a, "time_scale", 1) or 1,  # lab 3 v61 L3-0331
                status_bar_time=getattr(a, "status_bar_time", None),
                xct={
                    "xctestrun": str(xr),
                    "dir": str(d),
                    "receipt_sha256": cfg["app_receipt_sha256"],
                    "bundle_id": receipt["bundle_id"],
                    "executable": receipt["executable"],
                    "app_name": receipt["app_name"],
                    "config": str(cpath),
                },
            )
        )

        def alive(iname: str) -> bool:
            s2 = host.read_session() or {}
            return (
                s2.get("id") == iname
                and s2.get("state") not in ("ended", "failed")
                and host.supervisor_alive(s2)
            )

        pixels = TestPixels(
            host, cfg, iname
        )  # active-density r7: UI tests read the device's pixels

        try:
            same_ctx = None
            app_run = None
            while (
                host.time.time() < t0 + 240 * max(1, getattr(a, "time_scale", 1) or 1)
                and alive(iname)
                and app_run is None
                and not host._test_launch_blocked(
                    host.read_session() or {}, iname, None
                )
            ):
                # lab 4 L4-0100: a device takes its own run (the newest run may be another device's); solo unchanged
                app_run = (
                    host.own_app_run(host.read_session() or {})
                    if host.DEVICE
                    else (
                        host.own_app_run(host.read_session() or {})
                        or host._app_run_since(t0)
                    )
                )  # canon4.18
                pixels.poll()
                host.time.sleep(1)
            pixels.poll()
            blocked = None

            def launch_failed(iname: str, app_run: Path | None) -> bool:
                nonlocal blocked
                blocked = host._test_launch_blocked(
                    host.read_session() or {}, iname, app_run
                )
                return blocked is not None

            if not app_run:
                launch_failed(iname, app_run)
            if same and app_run:
                # the links go into the device prefix once the runtime has started (its stderr.log is open): the runtime first checks
                # that the prefix is fresh and empty (MEASURED: links made before that refused the launch, "DNS-SD prefix is not the
                # fresh empty owned short namespace"); the host app starts seconds later
                while (
                    host.time.time() < t0 + 240
                    and alive(iname)
                    and not (Path(app_run) / "stderr.log").exists()
                    and not launch_failed(iname, app_run)
                ):
                    host.time.sleep(0.1)
                pfx = (host.read_session() or {}).get("prefix")
                if pfx and not blocked and alive(iname):
                    try:
                        same_ctx = FX.SamePaths(pfx, same).__enter__()
                        note(f"same-path links in {pfx}")
                    except FX.ExecError as e:
                        note(f"same-path: {e}")
            bound = t0 + a.minutes * 60 - 30
            tsn = max(
                1, getattr(a, "time_scale", 1) or 1
            )  # lab 3 v61 L3-0331: the bounds are app seconds
            stop = "no-runner"
            if app_run and not blocked:
                stop = ft.watch(
                    app_run,
                    functools.partial(alive, iname),
                    bound,
                    a.test_hang * tsn,
                    a.stall * tsn if a.stall else a.stall,
                    note,
                    launch_failed=functools.partial(launch_failed, iname, app_run),
                    expect=chunk or cfg.get("only_identifiers"),
                )
        finally:
            pixels.close()
        note(f"iteration {iname} stop={stop} app_run={app_run}")
        try:
            host.cmd_down(argparse.Namespace(timeout=300))
        except host.Fail as f:
            note(f"down: {f.kind} {f.message}")
        if same_ctx is not None:
            try:
                same_ctx.__exit__(None, None, None)
            except OSError:
                pass  # the prefix went with the device
        if blocked:
            note(
                f"iteration {iname}: the launch stopped before the test runner started: {blocked}"
            )
            log.close()
            ft.publish_test_evidence(host.CFG, out, evidence_out)
            raise host.Fail(
                "launch-failed",
                f"the test launch stopped before the runner started: {blocked[:900]}",
                why="launch-blocked",
                test_dir=str(out),
                iteration=i,
                waited_s=round(host.time.time() - t0, 1),
                failed_step="test launch",
                failure_text=blocked[:900],
                evidence=str(out / "test.log"),
                next="frostline logs --run {} --launcher   (correct the launch error, then rerun the test{})".format(
                    iname, " with --replace" if a.name else ""
                ),
            )
        st = ft.started(app_run) if app_run else []
        old = set(line for line in skip.read_text().splitlines() if line)
        new = [x for x in dict.fromkeys(st) if x not in old]
        skip.write_text("".join(x + "\n" for x in sorted(old | set(new))))
        new_st = (ft.st_seen(ft.logs(app_run)) - st_seen_all) if app_run else set()
        st_seen_all |= new_st
        iterations.append(
            {
                "name": iname,
                "app_run": str(app_run) if app_run else None,
                "stop": stop,
                "new_started": len(new),
                "new_swift_testing": len(new_st),
                "seconds": round(host.time.time() - t0, 1),
                **({"session_tests": len(chunk)} if chunk else {}),
            }
        )
        if plan:  # C173: the next session takes the next tests (lab 2 t64: with the relaunch rules below, applied per session)
            cls = (
                ft.open_class(ft.logs(app_run))
                if (
                    app_run
                    and not new
                    and stop in ("exit", "test-hang", "stall", "bound")
                )
                else None
            )
            act, retries = ft.test_session_after(
                plan,
                chunk,
                new,
                new_st,
                cls,
                old,
                retries,
                getattr(a, "no_progress_retries", 2),
                iterations[-1]["seconds"],
            )
            if act == "skip-class":
                assert cls is not None
                skip.write_text("".join(x + "\n" for x in sorted(old | {cls})))
                iterations[-1]["skipped_class"] = cls
                note(
                    f"session {iname} died in class {cls} outside a test case: next session without it"
                )
            elif act == "retry":
                assert chunk is not None
                iterations[-1]["retry"] = True
                note(
                    f"session {iname!s} started none of its {len(chunk):d} tests ({stop!s}): retrying it ({int(retries):d} left)"
                )
            elif act == "drop":
                assert chunk is not None
                note(
                    f"session {iname!s} started none of its {len(chunk):d} tests: not run {' '.join(chunk[:8])!s}"
                )
            continue
        if stop == "suite":
            break
        if new or new_st:
            retries = max(0, getattr(a, "no_progress_retries", 2))
        if not new and app_run and stop in ("exit", "test-hang", "stall", "bound"):
            # lab 3 v58 (L3-0320): the host died outside a test case (a class's setUp/tearDown): skip that class and go on with
            # the tests not yet run (it was the end of the run: DuckDuckGo 974 of 1,429 tests never started)
            cls = ft.open_class(ft.logs(app_run))
            if cls and cls not in old:
                skip.write_text("".join(x + "\n" for x in sorted(old | {cls})))
                iterations[-1]["skipped_class"] = cls
                note(
                    f"iteration {iname} died in class {cls} outside a test case: relaunching without it"
                )
                continue
        if not new and not new_st:
            # canon4.12: a hosted test host can stall before its first test starts (2 of 7 WikipediaUnitTests launches on
            # 2026-11-07). lab 3 v62 (L3-0337): a host that crashes at a random time after launch (DuckDuckGo: SIGSEGV in
            # CoreFoundation from AssistantServices/Speech a few seconds in, MEASURED by the build stream) sometimes dies before
            # its next test starts; that iteration ended the run (--max-iterations 20 gave 4 iterations, 990 tests never ran).
            # Any iteration with no new test (XCTest started or Swift Testing seen) is now retried up to --no-progress-retries
            # times in a row (default 2; progress resets the count), bounded by --max-iterations.
            if retries > 0:
                retries -= 1
                iterations[-1]["retry"] = True
                note(
                    f"iteration {iname!s} started no new test ({stop!s}): retrying ({int(retries):d} left)"
                )
                continue
            break
    log.close()
    summary = ft.aggregate(iterations)
    summary.update(
        skipped_classes=[
            it["skipped_class"] for it in iterations if it.get("skipped_class")
        ]
    )
    if plan:  # C173
        started_keys = {host._test_id_key(y) for y in ft.started_all(iterations)}
        summary["sessions"] = {
            "max_tests_per_session": plan["n"],
            "selected": len(plan["tests"]),
            "sessions": len(iterations),
            "not_started": [
                x for x in plan["tests"] if host._test_id_key(x) not in started_keys
            ],
            "swift_testing_not_split": plan["swift_testing"],
        }
    # lab 3 v62 (L3-0339): the products copy (frostline-apps/xct-*) is removed after the run (2.9 GB after ~30 runs on the build
    # stream's CI host, MEASURED there); --keep-products keeps it. The logs and records stay in the test directory.
    if getattr(a, "keep_products", False):
        summary["products_copy"] = str(d)
    else:
        shutil.rmtree(d, ignore_errors=True)
        summary["products_copy"] = None
    summary.update(
        target=cfg["blueprint"],
        mode=cfg["mode"],
        xctestrun=str(xr),
        input=str(d),
        iterations_detail=iterations,
        seconds=round(host.time.time() - t_start, 1),
        finished=(not summary["sessions"]["not_started"])
        if plan
        else (iterations[-1]["stop"] == "suite" if iterations else False),
        recipe_sha256=host.hashlib.sha256(host.RECIPE.read_bytes()).hexdigest(),
    )
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    jpath = Path(a.junit).resolve() if a.junit else out / "junit.xml"
    junit = ft.junit(summary, cfg["blueprint"])
    (out / "junit.xml").write_text(junit)
    if jpath != out / "junit.xml":
        jpath.write_text(junit)
    ft.publish_test_evidence(host.CFG, out, evidence_out)
    counts = {
        k: summary[k]
        for k in ("run", "passed", "failed", "skipped", "crashed", "iterations")
    }
    sk = summary["skipped_classes"]
    ok = (
        summary["run"] > 0
        and summary["failed"] == 0
        and summary["crashed"] == 0
        and summary["finished"]
        and not sk
    )
    # 'run' is the count of tests that ran. The directory is test_dir.
    result = {
        "ok": ok,
        "target": cfg["blueprint"],
        "mode": cfg["mode"],
        **counts,
        "finished": summary["finished"],
        "seconds": summary["seconds"],
        "skipped_classes": sk,
        "device": dev or host.DEVICE,
        "same_paths": same,
        "summary": str(out / "summary.json"),
        "junit": str(jpath),
        "test_dir": str(out),
    }
    if not ok:
        result.update(ft.failure_result(summary, out))
    return result
