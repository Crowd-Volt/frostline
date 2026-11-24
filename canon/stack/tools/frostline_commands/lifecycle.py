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
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Never

import frostline_human as H

from .host import Host
from .schema import Command, Converter, Result, Route, Visibility, flag


@dataclass(frozen=True, slots=True)
class AddArgs:
    source: str | None = flag(
        None,
        "source",
        help="MyApp.app, or a .zip/.tar.gz holding one (an arm64 iOS simulator build)",
    )
    name: str | None = flag(
        None, "--name", help="the name to launch it by (default: the .app name)"
    )
    no_warm: bool = flag(
        False, "--no-warm", action="store_true", help="skip the warm-up launch"
    )
    replace: bool = flag(
        True, "--replace", visibility=Visibility.HIDDEN, action="store_true"
    )
    force: bool = flag(
        False,
        "--force",
        action="store_true",
        help="copy it again even when this build is already added unchanged",
    )
    shared: bool = flag(
        False,
        "--shared",
        action="store_true",
        help="multi-user box: add it for everyone (default: under your name, you/NAME)",
    )
    source_sig: str | None = flag(None, "--source-sig", visibility=Visibility.HIDDEN)
    from_name: str | None = flag(None, "--from-name", visibility=Visibility.HIDDEN)
    owner_force: bool = False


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
    sig = None
    if not getattr(a, "force", False):
        sig = (
            getattr(a, "source_sig", None)
            if a.source == "-"
            else (host.H.source_sig(src) if src.exists() else None)
        )
    owner = (
        host.CALLER if host.MULTI else None
    )  # lab 4 L4-0224: a caller's app is filed under apps/<caller>/ (--shared: for everyone)
    shared = bool(getattr(a, "shared", False))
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
                host.subprocess.run(
                    cli + ["screenshot", str(shot)], capture_output=True, env=env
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


ADD = Command(
    name="add",
    args_type=AddArgs,
    handler=add,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="install a simulator build (once per build)",
    examples=(
        "frostline add MyApp.app",
        "frostline add ~/Downloads/MyApp.zip",
        "frostline add build.tar.gz --name MyApp",
        "frostline add MyApp.app --no-warm      skip the first launch (it does the app's one-time work)",
    ),
    manifest_verbs={
        "add": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.add.r_add",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": None,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/lifecycle.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_ui.py",
                "frostline_users.py",
            ],
            "policy": ["add", "plan"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class RemoveArgs:
    target: str | None = flag(
        None,
        "target",
        help="the added app (name, OWNER/NAME, display name or bundle id)",
    )
    owner_force: bool = False


def remove(a: RemoveArgs | argparse.Namespace, host: Host) -> Result:
    """lab 4 L4-0224: remove an added app: the copy under STATE/apps and its sidecar records (launch settings, source
    signature, owner). Refused while a live session runs it, and for another caller's app (unless an admin with --force)."""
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


REMOVE = Command(
    name="remove",
    args_type=RemoveArgs,
    handler=remove,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="remove an added app (its copy; its saved data stays: frostline data clear)",
    examples=(
        "frostline remove MyApp",
        "frostline remove alice/MyApp --force   (an admin, another member's app)",
    ),
    manifest_verbs={
        "remove": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 120,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/lifecycle.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_users.py",
            ],
            "policy": ["remove", "plan"],
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class DataArgs:
    action: str | None = flag(None, "action", choices=["list", "clear"])
    target: str | None = flag(
        None,
        "target",
        nargs="?",
        help="clear: the app (added name, bundle id or .app path)",
    )
    all: bool = flag(
        False,
        "--all",
        action="store_true",
        help="clear: every app's data on this device",
    )
    keychain: bool = flag(
        False,
        "--keychain",
        action="store_true",
        help="clear: also delete the app's keychain items (the default)",
    )
    keep_keychain: bool = flag(
        False,
        "--keep-keychain",
        action="store_true",
        help="clear: keep the app's keychain items (as a Mac simulator reinstall does)",
    )
    force: bool = flag(
        False,
        "--force",
        action="store_true",
        help="clear: also delete a group container another installed app on this "
        "device uses (default: keep it, warn)",
    )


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
            try:
                import plistlib

                bid = plistlib.loads((Path(hit) / "Info.plist").read_bytes())[
                    "CFBundleIdentifier"
                ]
            except (OSError, KeyError, ValueError):
                raise host.Fail(
                    "usage", f"cannot read the bundle id of {hit}"
                ) from None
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


DATA = Command(
    name="data",
    args_type=DataArgs,
    handler=data,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="the apps' saved data (kept across down/up, as on the simulator): list or erase",
    examples=(
        "frostline data list",
        'frostline data clear "Ice Cubes"     erase one app\'s data on this device',
        "frostline --device d2 data clear --all",
    ),
    manifest_verbs={
        "data": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.data.r_data",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 120,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/lifecycle.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_users.py",
            ],
            "policy": ["data", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
        },
        "data clear": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.data.r_data",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 120,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/lifecycle.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_users.py",
            ],
            "policy": ["data", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
        },
        "data list": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.data.r_data",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 120,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/lifecycle.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_users.py",
            ],
            "policy": ["data", "free"],
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
    },
)


@dataclass(frozen=True, slots=True)
class DownArgs:
    timeout: float = flag(240, "--timeout", convert=float)
    no_refill: bool = flag(
        False, "--no-refill", visibility=Visibility.HIDDEN, action="store_true"
    )
    all: bool = flag(
        False,
        "--all",
        action="store_true",
        help="stop every device of yours (on a shared box only your own; never the "
        "runtime's background device) and report what is left",
    )
    purge: bool = flag(
        False,
        "--purge",
        action="store_true",
        help="also delete the kept dev source checkout (a plain down keeps it when "
        "it fits the keep cap and the filesystem has 50 GiB free; the next dev can reuse prepare)",
    )
    wait: bool = flag(
        False,
        "--wait",
        action="store_true",
        help="wait until no process of the device (with --all: of those devices) is left, up to --timeout, then say so",
    )
    session: str | None = flag(
        None,
        "--session",
        metavar="SID",
        help="stop only this session: when the device runs another session now (or none), "
        "nothing is stopped and the answer says so (not_current). For scripts and tools that mean the session they started or saw",
    )
    started_before: float | None = flag(
        None,
        "--started-before",
        convert=float,
        visibility=Visibility.HIDDEN,
        metavar="EPOCH",
    )
    unclaimed: bool = flag(
        False,
        "--only-unclaimed",
        visibility=Visibility.HIDDEN,
        dest="unclaimed",
        action="store_true",
    )
    why: str | None = flag(None, "--why", visibility=Visibility.HIDDEN)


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
    host._bg_release_if_due()  # canon4.15/4.16
    try:
        return _teardown_result(_cmd_down(host, a, s, pool_epoch))
    finally:
        host._bg_hold()  # canon4.16: the hold counts from the user's last down


def _down_all(host: Host, a: DownArgs | argparse.Namespace) -> Result:
    """tooling lane (audit row 7): `down --all [--wait]`: stop every device of the caller (on a shared box only the caller's
    own; never the runtime's background device), then check that none of their processes is left and report what is"""
    import frostline_ps as PS

    member = (
        host.MULTI
        and not host.GATED
        and host.CALLER
        and not host.USERS.is_admin(host.CALLER)
    )
    withdrawn = host._pool_withdraw_all(
        member
    )  # lab 3 v198 (REVIEW-1266 P1-3): before the snapshot, so no refill starts after it
    mine = [
        r
        for r in host._ps_sessions(include_internal=False)
        if not member or r.get("owner") == host.CALLER
    ]
    # lab 3 v198 (REVIEW-1266 P3, MEASURED in the two-user proof): another member's free pool standby is not named either
    pool_free = (
        {d for d, x in host._pool_standbys() if (x.get("standby") or {}).get("pool")}
        if member
        else set()
    )
    skipped = [
        r["device"]
        for r in host._ps_sessions(include_internal=False)
        if r not in mine and r["device"] not in pool_free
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
            for x in host._ps_sessions(include_internal=False)  # noqa: E731
            if (x["device"], x.get("session")) in meant
        )

    if a.wait:
        ok, waited, left, live = PS.wait_gone(
            prefixes, PS.scan, live_fn, timeout=a.timeout
        )
    else:
        left, live = [p for p in PS.scan() if p.get("prefix") in prefixes], live_fn()
        ok, waited = not left and not live, 0.0
    others = PS.table(host._ps_sessions(), PS.scan())["leftover"]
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
    if withdrawn:
        out["refills_withdrawn"] = withdrawn
    if skipped:
        out["not_yours"] = skipped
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
            next=PS.leftover_next([{"pids": [p["pid"] for p in left]}])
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
    if s.get("state") not in ("ended", "failed"):
        host.killrun(s, "KILL")
        s["state"], s["ended"] = "ended", host.time.time()
        host.write_session(s, fields=("state", "ended"))
    left, reaped = host.reap_leftovers(
        s
    )  # lab 3 v53 L3-0299: down reaps what the teardown left (exact PIDs)
    waited = None
    if getattr(a, "wait", False) and s.get(
        "prefix"
    ):  # perf-census wishlist: one device, verifiably stopped (as down --all --wait)
        import frostline_ps as PS

        gone, waited, still, _ = PS.wait_gone(
            {s["prefix"]},
            PS.scan,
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


DOWN = Command(
    name="down",
    args_type=DownArgs,
    handler=down,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    examples=(
        "frostline down",
        "frostline down --all --wait   (every device of yours, and check that nothing is left)",
    ),
    manifest_verbs={
        "down": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.down.r_down",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/lifecycle.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_ps.py",
                "frostline_users.py",
            ],
            "policy": ["down", "late"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class RelaunchArgs:
    timeout: float = flag(120, "--timeout", convert=float)
    clear_state: bool = flag(
        False,
        "--clear-state",
        action="store_true",
        help="start from the launch-time app data (Maestro clearState)",
    )
    keychain: bool = flag(
        False,
        "--keychain",
        action="store_true",
        help="with --clear-state: also delete the app's keychain items (the default)",
    )
    keep_keychain: bool = flag(
        False,
        "--keep-keychain",
        action="store_true",
        help="with --clear-state: keep the app's keychain items",
    )
    force: bool = flag(
        False,
        "--force",
        action="store_true",
        help="with --clear-state: also delete a group container another installed app "
        "on this device uses (default: keep it, warn)",
    )
    reset: tuple[str, ...] | None = flag(
        None,
        "--reset",
        action="append",
        help="canon4.8: reset this application-home path (relative to /Users/runner) "
        "to the launch-time seed; repeatable",
    )
    state_from: str | None = flag(
        None,
        "--state-from",
        help="canon4.8 lab bisect: start the next generation from this tree (a directory under the run)",
    )
    keep_all_state: bool = flag(
        False,
        "--keep-all-state",
        action="store_true",
        help="canon4.8: do not apply the default resets",
    )
    app: str | None = flag(
        None,
        "--app",
        help="run this .app build instead (restaged and verified; needs a session with the device host: up --dev). "
        "The device jobs and LaunchServices stay up",
    )
    until: str = flag(
        "ready",
        "--until",
        choices=("first-ui", "ready"),
        help="return at the first UI frame, or when ready (default)",
    )
    app_only: bool = flag(
        False,
        "--app-only",
        action="store_true",
        help="keep the device's display and system services running; restart only the app process (same bundle id, Info.plist and entitlements; refused, with the reason, when the "
        "build needs a full relaunch)",
    )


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
    try:
        if getattr(a, "app_only", False):  # lab 4 L4-0141
            return _relaunch_app_only(host, s, a, app_run, fr)
        return _relaunch(host, s, a, app_run, fr)
    finally:
        os.close(lock_fd)


def _relaunch(
    host: Host, s: dict, a: RelaunchArgs | argparse.Namespace, app_run: Path, fr: Path
) -> Result:
    gen = host._generation(fr)
    old = host.app_pid(s)
    t0 = host.time.time()
    # lab 4 L4-0140: restage (and refuse) before the session is marked relaunching
    staged = host._relaunch_stage(s, a) if getattr(a, "app", None) else None
    cfd, ctl = host.control_dir(
        app_run
    )  # lab 3 v163: requests go to the host-owned control folder, never to the run folder
    os.close(cfd)
    cur = host.read_session() or s
    cur.update(state="relaunching", relaunch_t0=t0)
    host.write_session(cur, fields=("state", "relaunch_t0"))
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
    phase = {}
    cfd, ctl = host.control_dir(app_run)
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
        cur = host.read_session() or s
        cur.update(state="ready" if host.supervisor_alive(cur) else cur.get("state"))
        host.write_session(cur, fields=("state",))
        raise host.Fail(kind, msg, phases=phase, **out)

    archive = fr.parent / (f"frames.g{int(gen):d}")
    deadline = t0 + 40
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
            "the runner did not take the relaunch request within 40 s (is this a canon4.6 launch?)",
        )
    # the new generation: fresh frames/, so the input/text channels restart at 1 and the context id is re-read
    for name in ("plan", "text", "context"):
        try:
            host.counter_path(s, name).unlink()
        except OSError:
            pass
    new = None
    deadline = host.time.time() + 30
    while host.time.time() < deadline and new is None:
        if "displayhost" not in phase and (fr / "provider-stage-pid.txt").exists():
            phase["displayhost"] = round(host.time.time() - t0, 2)
        new = host._new_app(s, old, 0.1)
    if new is None:
        # the runner starts a relaunched generation that dies early once more (P70 auto-retry): a further frames switch
        new = host._new_app(s, old, 90)
        phase["auto_retry"] = host._generation(fr) > gen + 1
        if new is None:
            fail(
                "launch-failed", "no new app process within 120 s of the frames switch"
            )
    phase["app_spawn"] = round(host.time.time() - t0, 2)
    out["pid"] = new
    first = None
    watch = (
        host.HomeWatch(s, 0.5)
        if host.fixture(s) and not body.get("app")
        else host.ReadyWatch(s, grace=30.0, from_end=True)
    )  # canon4.11 H13; lab 2 C55: --app = any app
    deadline = host.time.time() + a.timeout
    until_first = getattr(a, "until", None) == "first-ui" and isinstance(
        watch, host.ReadyWatch
    )  # lab 4 L4-0140 (build stream rung 2, ask 2)
    while (
        host.time.time() < deadline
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
            nxt = host._new_app(s, new, 90)  # P70 auto-retry of an early death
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
            f"home not ready within {a.timeout:.0f} s of the relaunch",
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
    for _ in range(40):
        ctx = host.context_id(fr)
        if ctx:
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
    cur = host.read_session() or s
    cur.update(
        state="ready",
        generation=host._generation(fr),
        context=ctx or cur.get("context"),
    )
    cur.setdefault("relaunches", []).append(rec)
    host.write_session(cur, fields=("state", "generation", "context", "relaunches"))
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
    host: Host, s: dict, a: RelaunchArgs | argparse.Namespace, app_run: Path, fr: Path
) -> Result:
    """lab 4 L4-0141 (build stream ask 3): `relaunch [--app PATH] --app-only`. The runner verifies the restaged build, writes
    frames/app-only.req and kills the app by its exact PID; DisplayHost retires the old scene and leases and spawns the app again
    in the same generation (a new scene client for the same bundle id). No frames archive, no new darlingserver, DisplayHost or
    jobs. Refused (the reason, and `next`) when the build needs a full relaunch."""
    why = host._app_only_refusal(s, a, fr)
    if why:
        raise host.Fail(
            "usage",
            f"app-only refused: {why}",
            needs="relaunch without --app-only (or down + up)",
            next="frostline relaunch%s --until first-ui"
            % (f" --app {a.app}" if getattr(a, "app", None) else ""),
        )
    gen, old, t0 = host._generation(fr), host.app_pid(s), host.time.time()
    staged = host._relaunch_stage(s, a) if getattr(a, "app", None) else None
    old_done = None
    try:
        old_done = json.loads((fr / "app-only.done").read_text()).get("cycle")
    except (OSError, ValueError):
        pass
    watch = host.ReadyWatch(s, grace=30.0, from_end=True)
    watch._find()  # the milestone offset before the new app writes any
    cfd, ctl = host.control_dir(
        app_run
    )  # lab 3 v163: the host-owned control folder (refused before the session changes)
    cur = host.read_session() or s
    cur.update(state="relaunching", relaunch_t0=t0)
    host.write_session(cur, fields=("state", "relaunch_t0"))
    n = 1 + sum(1 for _ in ctl.glob(f"frostline-relaunch-{int(gen):d}-ao*"))
    req = ctl / (f"frostline-relaunch-{int(gen):d}-ao{int(n):04d}.req")
    body = {"t": t0, "from_pid": old, "generation": gen, "app_only": True}
    if staged:
        body.update(
            app=staged["app"],
            app_dir=staged["dir"],
            receipt_sha256=staged["receipt_sha256"],
        )
    try:
        host.control_write(cfd, req.name, body)
    finally:
        os.close(cfd)
    phase = {"stage_s": staged["stats"]["seconds"]} if staged else {}
    out = {"generation": gen, "from_pid": old, "app_only": True, "request": req.name}
    if staged:
        out["stage"] = staged["stats"]

    def fail(kind: str, msg: str) -> Never:
        cur = host.read_session() or s
        cur.update(state="ready" if host.supervisor_alive(cur) else cur.get("state"))
        host.write_session(cur, fields=("state",))
        raise host.Fail(kind, msg, phases=phase, **out)

    new, deadline = None, t0 + 30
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
        fail("timeout", "DisplayHost did not replace the app within 30 s")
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
    deadline = host.time.time() + a.timeout
    while (
        host.time.time() < deadline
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
            f"no first UI within {a.timeout:.0f} s of the app-only relaunch",
        )
    phase["first_ui_s"] = round(watch.first_ui - t0, 3) if watch.first_ui else None
    if not until_first:
        phase.update(
            ready_by=watch.by,
            stable_ready_s=round(watch.ready() - t0, 3) if watch.ready() else None,
            ready_frame=watch.frame_wait,
        )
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
    cur = host.read_session() or s
    cur.update(state="ready", generation=gen)
    ctx = host.context_id(fr)
    if ctx:
        cur["context"] = ctx
    cur.setdefault("relaunches", []).append(rec)
    host.write_session(cur, fields=("state", "generation", "context", "relaunches"))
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


RELAUNCH = Command(
    name="relaunch",
    args_type=RelaunchArgs,
    handler=relaunch,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    manifest_verbs={
        "relaunch": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.relaunch.<lambda>",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/lifecycle.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["relaunch", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class TestArgs:
    target: str | None = flag(
        None,
        "target",
        help="the test products directory (with the .xctestrun) or the .app / .xctest in it",
    )
    xctestrun: str | None = flag(
        None,
        "--xctestrun",
        help="the .xctestrun file (default: the only one next to TARGET)",
    )
    target_name: str | None = flag(
        None,
        "--target",
        dest="target_name",
        help="TestTarget (BlueprintName) when the .xctestrun has several",
    )
    name: str | None = flag(
        None,
        "--name",
        help="the name of this test run (its results are RUNS/NAME.test); default test-<UTC time>",
    )
    replace: bool = flag(
        False,
        "--replace",
        action="store_true",
        help="with --name: run again under a name that was used before (its old results are removed)",
    )
    minutes: int = flag(
        10,
        "--minutes",
        convert=Converter.MINUTES,
        metavar="N",
        help="bound of each iteration: wall-clock minutes, 1..1440 (default 10)",
    )
    max_iterations: int = flag(
        6,
        "--max-iterations",
        convert=int,
        help="relaunches after a crash or hang (each skips started tests)",
    )
    max_tests_per_session: str | None = flag(
        None,
        "--max-tests-per-session",
        metavar="N|auto",
        help="lab 2 C173: run the bundle in sessions of N tests (auto: sized "
        "from the measured per-test time to end before --minutes); one summary and JUnit file for all of them. "
        "Swift Testing @Test functions are not split",
    )
    no_progress_retries: int = flag(
        2,
        "--no-progress-retries",
        convert=int,
        metavar="N",
        help="lab 3 v62: relaunch up to N times in a row when an iteration started no new test (a host crash "
        "that lands between tests); progress resets the count. 0 = stop at the first such iteration",
    )
    keep_products: bool = flag(
        False,
        "--keep-products",
        action="store_true",
        help="lab 3 v62: keep the copy of the products the run makes (frostline-apps/xct-*); removed by default",
    )
    test_hang: int = flag(
        150,
        "--test-hang",
        convert=int,
        help="a test with no result line after this many seconds is stopped (0 = off)",
    )
    time_scale: int = flag(
        1,
        "--time-scale",
        convert=int,
        metavar="N",
        help="device clocks at 1/N (frostline up --time-scale); "
        "--test-hang and the stall bound are app seconds",
    )
    status_bar_time: str | None = flag(
        None,
        "--status-bar-time",
        metavar="H:MM",
        help=H.STATUS_BAR_TIME_HELP,
        convert=H.status_bar_time,
    )
    test_timeout: int = flag(
        0,
        "--test-timeout",
        convert=int,
        help="XCTest per-test execution allowance (FROSTLINE_XCT_TIMEOUT; 0 = off)",
    )
    stall: int = flag(
        240,
        "--stall",
        convert=int,
        help="stop when the test process printed no suite line after this many seconds",
    )
    evidence_dir: str | None = flag(
        None, "--evidence-dir", visibility=Visibility.HIDDEN
    )
    junit: str | None = flag(
        None, "--junit", help="JUnit XML output path (default RUN.test/junit.xml)"
    )
    variant: str = flag(
        "",
        "--variant",
        help="diagnostic launch variant tokens (as up; e.g. a bisect core-<name>)",
    )
    reduce_motion: str | None = flag(
        None,
        "--reduce-motion",
        nargs="?",
        const="on",
        choices=("on", "off"),
        help="Settings > Accessibility > Motion > Reduce Motion for this device; kept for later launches until set again, as on a simulator",
    )
    non_blinking_cursor: str | None = flag(
        None,
        "--non-blinking-cursor",
        nargs="?",
        const="on",
        choices=("on", "off"),
        help="Settings > Accessibility > Motion > Prefer Non-Blinking Cursor for this device; kept for later launches until set again, as on a simulator",
    )
    autocorrect: str | None = flag(
        None,
        "--autocorrect",
        nargs="?",
        const="on",
        choices=("on", "off"),
        help="Settings > General > Keyboard > Auto-Correction (on by default; --autocorrect off turns it off) for this device; kept for later launches until set again, as on a simulator",
    )
    prediction: str | None = flag(
        None,
        "--prediction",
        nargs="?",
        const="on",
        choices=("on", "off"),
        help="Settings > General > Keyboard > Predictive Text (on by default; --prediction off turns it off) for this device; kept for later launches until set again, as on a simulator",
    )
    language: str | None = flag(
        None,
        "--language",
        help="the device language for the run, e.g. fr-FR (as frostline up --language; default en-US "
        "on a new device). XCUIApplication launchArguments -AppleLanguages still win in the app, as on the Mac",
    )
    locale: str | None = flag(
        None,
        "--locale",
        help="the device region format, e.g. fr_FR (as frostline up --locale)",
    )
    device_type: str | None = flag(
        None,
        "--device-type",
        metavar="NAME",
        help="device screen size and identity (as frostline up --device-type; list: frostline devices types)",
    )
    same_path: tuple[str, ...] = flag(
        (),
        "--same-path",
        action="append",
        metavar="HOST[=GUEST]",
        help="lab 3 v58: also show this host directory at its own path inside the device (e.g. the project source a test reads)",
    )
    no_same_path: bool = flag(
        False, "--no-same-path", action="store_true", help="lab 3 v58: no identity maps"
    )
    list: bool = flag(
        False,
        "--list",
        action="store_true",
        help="lab 2 C155: print the bundle's test identifiers (Class/method) and the ones "
        "the .xctestrun selects, without running anything (unit and UI bundles)",
    )
    path_alias: tuple[str, ...] = flag(
        (), "--path-alias", visibility=Visibility.HIDDEN, action="append"
    )
    clear_state: bool = flag(
        False,
        "--clear-state",
        action="store_true",
        help="erase the test host app's saved data on this device first (a "
        "fresh target app)",
    )
    keychain: bool = flag(
        False,
        "--keychain",
        action="store_true",
        help="with --clear-state: also delete the host app's keychain items (the "
        "default)",
    )
    keep_keychain: bool = flag(
        False,
        "--keep-keychain",
        action="store_true",
        help="with --clear-state: keep the host app's keychain items",
    )
    force: bool = flag(
        False,
        "--force",
        action="store_true",
        help="with --clear-state: also delete a group container another installed app "
        "on this device uses (default: keep it, warn)",
    )
    cpus: str | None = flag(
        None,
        "--cpus",
        help="CPU budget: auto (devices: a fair block of the host CPUs; live devices are re-split), share "
        "(shared CPUs, pools sized to the fair share), all, a list like 0-2,5, or a count N (N dedicated CPUs, never "
        "re-split: use it for motion and timing reviews). The JSON states the budget as app_cpus",
    )
    slots: int | None = flag(
        None,
        "--slots",
        convert=int,
        choices=range(1, 65),
        metavar="N",
        help="with --cpus auto: split the host into at least N blocks (default: live devices + 1; FROSTLINE_DEVICE_SLOTS)",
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
    with host.session_lock(out):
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
    src = Path(a.target).resolve()
    xr = Path(a.xctestrun).resolve() if a.xctestrun else None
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
        except (
            Exception
        ) as e:  # a malformed or foreign bundle: a usage error, never a traceback
            raise host.Fail("usage", f"cannot list the tests: {e}") from e
    try:
        recipe = json.loads((host.CANON / "core.json").read_text())
        pick = (recipe.get("additions_xct") or {}).get("path")
        platform = (
            Path(pick.replace("${STATE}", str(host.R))) / "resources" if pick else None
        )
        d, cfg = ft.prepare(xr, a.target_name, platform=platform)
    except (ValueError, FileNotFoundError, KeyError) as e:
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


TEST = Command(
    name="test",
    args_type=TestArgs,
    handler=run_test,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="canon4.9: run an XCTest bundle (JUnit XML + summary)",
    manifest_verbs={
        "test": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": None,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/lifecycle.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_exec.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_test.py",
            ],
            "policy": ["test", "busy"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        },
        "test --headless": {
            "parser": "frostline_exec.test_main",
            "json": "local",
            "human": "frostline_exec.test_main",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": None,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/lifecycle.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_exec.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_test.py",
            ],
            "policy": ["test", "busy"],
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        },
    },
)


COMMANDS = (
    ADD,
    REMOVE,
    DATA,
    DOWN,
    RELAUNCH,
    TEST,
)
