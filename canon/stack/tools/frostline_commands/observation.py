"""CLI declarations and effects for observation."""

import argparse
import hashlib
import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import frostline_errors as ERR
import frostline_human as H
import frostline_ui as U
import frostline_users as USERS
from frostline_look import DEFAULT_LABEL_LIMIT

from .host import Host
from .schema import CodeMode, Command, Result, Route, Visibility, flag


@dataclass(frozen=True, slots=True)
class ScreenshotArgs:
    path: str | None = flag(None, "path", nargs="?")
    native: bool = flag(
        False,
        "--native",
        action="store_true",
        help="render the screen at the scale the app sees (3x: 1206x2622, Apple's @3x screenshot size) instead of the presented 402x874 frame; ~0.1-0.5 s",
    )
    alpha: bool = flag(
        False,
        "--alpha",
        action="store_true",
        help="keep the captured alpha channel in the PNG",
    )
    scale: int | None = flag(
        None,
        "--scale",
        choices=(1, 2, 3),
        help="with --native: render at this scale",
        convert=int,
    )


def screenshot(
    a: ScreenshotArgs | argparse.Namespace,
    host: Host,
    *,
    on_frame: Callable[[bytes, int, int], None] | None = None,
) -> Result | None:
    scale = getattr(a, "scale", None)
    if scale is not None and scale not in (1, 2, 3):
        raise host.Fail(
            "usage",
            f"invalid screenshot scale {scale!r}; use 1, 2 or 3",
            next="frostline screenshot PATH --native --scale 3",
        )
    if a.path == "-":
        host.check_read_sources()
    elif a.path:
        refusal = ERR.screenshot_destination(Path(a.path), create_parents=True)
        if refusal:
            error, message, next_step = refusal
            raise host.Fail(error, message, next=next_step)

    encode = host.png_bytes
    if getattr(a, "alpha", False):
        from frostline_record import png

        def encode(raw: bytes, *, w: int, h: int) -> bytes:
            return png(raw, w, h, alpha=True)

    s = host.live_session(
        need_ready=False
    )  # L4-0183: a stuck "launching" session's frame is the most useful evidence
    if getattr(a, "native", False) or getattr(
        a, "scale", None
    ):  # lab 3 v126: an Nx render (Apple's @3x size at N = 3)
        if s.get("state") != "ready":
            raise host.Fail(
                "no-session",
                "session is {}; a native screenshot needs a ready screen".format(
                    s.get("state")
                ),
                state=s.get("state"),
            )
        t0 = time.time()
        raw, w, h, info = host.native_frame(
            s, scale=int(getattr(a, "scale", None) or 0)
        )
        o = host.scene_orientation(s)
        raw, w, h = host.rotate_upright(raw, w, h, o)
        if on_frame:
            on_frame(raw, w, h)
        image = encode(raw, w=w, h=h)
        out = {
            "ok": True,
            "w": w,
            "h": h,
            "scale": info.get("scale"),
            "native": True,
            "render_ms": info.get("render_ms"),
            "total_ms": round((time.time() - t0) * 1000),
            "png_bytes": len(image),
        }
        if o != 1:
            out["orientation"] = o
        if a.path == "-":
            sys.stdout.buffer.write(image)
            sys.stdout.flush()
            out["path"] = "-"
            host.emit(out, sys.stderr)
            return None
        path = (
            Path(a.path)
            if a.path
            else Path(s["run"])
            / "shots"
            / ("{}-native.png".format(time.strftime("%H%M%S", time.gmtime())))
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(image)
        out["path"] = str(path)
        return out
    raw = host.frame_bytes(s)
    if not raw:
        if s.get("state") != "ready":
            raise host.Fail(
                "no-session",
                "session is {} and DisplayHost has no frame yet".format(s.get("state")),
                state=s.get("state"),
            )
        raise host.Fail("gone", "no framebuffer")
    o = host.scene_orientation(s)  # lab 2 C119: upright in the interface orientation
    up, w, h = host.interface_frame(raw, o, size=host.screen_size(s, raw=raw))
    if on_frame:
        on_frame(up, w, h)
    image = encode(up, w=w, h=h)
    out = {
        "ok": True,
        "w": w,
        "h": h,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "png_bytes": len(image),
    }
    if s.get("state") != "ready":
        out["state"] = s.get("state")
        print(
            "frostline: session is still {}; this is the current launch frame, not a ready screen".format(
                s.get("state")
            ),
            file=sys.stderr,
        )
    if o != 1:
        out["orientation"] = o
    if a.path == "-":
        sys.stdout.buffer.write(image)
        sys.stdout.flush()
        out["path"] = "-"
        host.emit(out, sys.stderr)
        return None
    path = (
        Path(a.path)
        if a.path
        else Path(s["run"])
        / "shots"
        / ("{}.png".format(time.strftime("%H%M%S", time.gmtime())))
    )
    if not a.path:
        path = path.with_name(path.stem + f"-{int(time.time() % 1 * 1000):03d}.png")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(image)
    out["path"] = str(path)
    return out


SCREENSHOT = Command(
    name="screenshot",
    args_type=ScreenshotArgs,
    handler=screenshot,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE, Route.CODE_MODE)),
    examples=(
        "frostline screenshot",
        "frostline screenshot /var/lib/frostline/shots/home.png",
        "frostline screenshot - > s.png   (PNG on stdout)",
    ),
    code_mode=CodeMode(
        ((("path", "string"), ("native?", "boolean"), ("scale?", "1 | 2 | 3")),),
        "FrostlineResult & { artifact: FrostlineArtifact }",
        doc="Save a PNG to out/ in the caller artifact area for sharing or comparison.",
    ),
    manifest_routes={
        "screenshot": {
            "cli": ["screenshot"],
            "scope": "drive",
            "pos": ["PO"],
            "min_pos": 1,
            "flags": {"--native": "F", "--scale": "W"},
            "writes": True,
        }
    },
    manifest_verbs={
        "screenshot": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.screenshot.r_screenshot",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_errors.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_record.py",
            ],
            "policy": ["screenshot", "free"],
            "skill": False,
            "cli_only": "Use code mode for typed device operations.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class StatsArgs:
    seconds: float = flag(
        5.0,
        "--seconds",
        metavar="N",
        help="the window, in wall seconds (default 5; 0.2 to 600)",
        convert=float,
    )


def stats(a: StatsArgs | argparse.Namespace, host: Host) -> Result:
    """tooling lane (audit row 8): one measured window: the app's frame rate where it can be known (Metal layer frame
    statistics), what the screen and the compositor did (labelled as such), and memory and CPU of every process of the device"""
    import frostline_ps as PS
    import frostline_stats as ST

    if not 0.2 <= a.seconds <= 600:
        raise host.Fail("usage", "--seconds takes 0.2 to 600 (wall seconds)")
    s = host.live_session(need_ready=False)
    prefix = str(s.get("prefix") or "")
    pids = sorted(r["pid"] for r in PS.scan() if prefix and r.get("prefix") == prefix)
    pid = host.app_pid(s)
    if pid and pid not in pids:
        pids.append(pid)
    if not pids:
        raise host.Fail(
            "gone", "no process of this device is running", next="frostline status"
        )
    log = os.path.join(s["app_run"], "stderr.log") if s.get("app_run") else None
    out = ST.measure(
        s, pids, pid, a.seconds, host.frames(s), log, enabled=bool(s.get("framestats"))
    )
    if host.HUMAN:
        print("\n".join(ST.render(out)))
        sys.exit(0)
    return out


STATS = Command(
    name="stats",
    args_type=StatsArgs,
    handler=stats,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="is it smooth, is it leaking: one measured window with the app's frame rate (Metal apps started with up --framestats), what the screen showed (labelled: not the app's rate), and memory and CPU of every process of the device",
    examples=(
        "frostline stats --seconds 5 --json",
        "frostline up Game --framestats; frostline stats --seconds 10   (the app's own frame rate)",
    ),
    manifest_routes={
        "stats": {
            "cli": ["stats"],
            "scope": "drive",
            "pos": [],
            "flags": {"--seconds": "N:600"},
        }
    },
    manifest_verbs={
        "stats": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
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
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_ps.py",
                "frostline_stats.py",
            ],
            "policy": ["stats", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class LookArgs:
    image: bool = flag(
        False,
        "--image",
        action="store_true",
        help="include the presented 1x image inline in JSON",
    )
    zoom: str | None = flag(
        None,
        "--zoom",
        metavar="LABEL|ID|x,y,w,h",
        help="include one small native 3x crop inline in JSON",
    )
    labels: int = flag(
        DEFAULT_LABEL_LIMIT,
        "--labels",
        metavar="N",
        help="label limit (default %(default)s, prioritizes controls; 0 skips the tree read)",
        convert=int,
    )
    all_labels: bool = flag(
        False,
        "--all-labels",
        action="store_true",
        help="show every visible label in the tree",
    )
    diff: str | None = flag(
        None,
        "--diff",
        nargs="?",
        const="last",
        metavar="last|baseline:NAME",
        help="return the changed region since your last look, or compare with a named baseline through the installed command",
    )
    mask: tuple[str, ...] | None = flag(
        None,
        "--mask",
        action="append",
        metavar="NAME|x,y,w,h",
        help="with --diff: leave a part of the screen out of the comparison: status-bar, home-indicator, or a rectangle x,y,w,h in points (repeatable). Nothing is masked unless you ask: the whole frame is compared",
    )
    save_baseline: str | None = flag(
        None,
        "--save-baseline",
        metavar="NAME",
        help="keep this look (a 1x picture and its labels) as .frostline/baselines/NAME.png and .json in the project (read it before you commit it: a look can show account data)",
    )
    only: str | None = flag(
        None,
        "--only",
        choices=("buttons", "fields", "text", "all"),
        help='short rows instead of labels: generation-pinned ref (@e1~s1), label, role and tap centre of the buttons, fields or text on the screen; an unlabeled control gets a ref and a description. Then `tap @e2~s1`, `type @e3~s1 "text"` (an old ref fails closed with the current rows)',
    )
    broker_frame: bool = flag(
        False, "--broker-frame", action="store_true", visibility=Visibility.HIDDEN
    )
    perception_wire: bool = flag(
        False, "--perception-wire", action="store_true", visibility=Visibility.HIDDEN
    )
    remember_frame: bool = flag(
        False, "--remember-frame", action="store_true", visibility=Visibility.HIDDEN
    )
    inline_png: bool = flag(
        False, "--inline-png", action="store_true", visibility=Visibility.HIDDEN
    )


def look(a: LookArgs | argparse.Namespace, host: Host) -> Result:
    from types import SimpleNamespace

    import frostline_look as LK

    return LK.observe(
        cast(argparse.Namespace, a),
        SimpleNamespace(
            live_session=host.live_session,
            frame_bytes=host.frame_bytes,
            screen_size=host.screen_size,
            scene_orientation=host.scene_orientation,
            interface_size=host.interface_size,
            url_routes=host.url_routes,
            screen_rows=host.screen_rows,
            get_tree=host.get_tree,
            nodes_to_interface=host.nodes_to_interface,
            GFLAGS=host.GFLAGS,
            interface_frame=host.interface_frame,
            action_evidence_path=host.action_evidence_path,
            native_frame=host.native_frame,
            rotate_upright=host.rotate_upright,
            png_bytes=host.png_bytes,
            STATUS_ROWS=host.STATUS_ROWS,
            STATE=host.STATE,
            Fail=host.Fail,
        ),
    )


LOOK = Command(
    name="look",
    args_type=LookArgs,
    handler=look,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE, Route.CODE_MODE)),
    summary="read labels, roles, frames and the screen verdict. Request an image, detail crop, or change region",
    examples=(
        "frostline look --json",
        "frostline look --image --json",
        'frostline look --zoom "Continue" --json',
        "frostline look --diff --json",
        "frostline screenshot evidence.png --native",
    ),
    code_mode=CodeMode(
        (
            (
                ("image?", "boolean"),
                ("labels?", "number"),
                ("only?", '"buttons" | "fields" | "text" | "all"'),
                ("zoom?", "string | FrostlineRect"),
                ("diff?", "boolean"),
            ),
        ),
        "FrostlineLook",
        doc="Perceive the screen. Zoom takes an exact label, accessibility id or region in points. Choose one image, zoom or diff mode.",
    ),
    manifest_routes={
        "look": {
            "cli": ["look"],
            "scope": "drive",
            "pos": [],
            "flags": {
                "--zoom": "T",
                "--labels": "N:200",
                "--all-labels": "F",
                "--only": "W",
                "--diff": "T",
                "--mask": "T+",
                "--save-baseline": "PO",
                "--compare": "PI",
            },
            "screen": True,
            "writes_flags": ["--save-baseline"],
        }
    },
    manifest_verbs={
        "look": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.look.r_look",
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
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_look.py",
                "frostline_parser.py",
            ],
            "policy": ["look", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class UiTreeArgs:
    all: bool = flag(
        False,
        "--all",
        action="store_true",
        help="every view, not only labelled ones, and every element of a long list or table, unbanded (the default reads only the visible rows of a long table). Still bounded: lists over 4000 elements are not read, a slow container is cut, and one read stops after 1.5 s. Slow on a long list (a 3000-row table: about 1 s of the app's main thread)",
    )
    compact: bool = flag(
        False,
        "--compact",
        action="store_true",
        help="JSON: short rows in screen order (label, centre, frame, button)",
    )
    text: bool = flag(
        False,
        "--text",
        action="store_true",
        help="readable rows (label, button, tap centre) even when stdout is not a terminal",
    )
    hit: bool = flag(
        False,
        "--hit",
        action="store_true",
        help="lab 2 t115: every visible node also gets hit (XCUITest isHittable) and hit_by / hit_by_cls (what receives a touch at its centre); costs a hit test per node",
    )
    diff: bool = flag(
        False,
        "--diff",
        action="store_true",
        help="only what changed since the previous ui-tree read: added, removed, moved",
    )


def ui_tree(a: UiTreeArgs | argparse.Namespace, host: Host) -> Result:
    s = host.live_session()
    r = host.get_tree(
        s,
        a.all,
        " hit" if getattr(a, "hit", False) else "",
        deadline=host.time.monotonic() + host.text_cmd_timeout(),
    )  # lab 2 t115: --hit = the hit pass on every node
    nodes = r.get("nodes", [])
    if getattr(
        a, "text", False
    ):  # DOGFOOD-1 #22: the readable rows a terminal gets, for a caller whose stdout is a pipe
        o = host.scene_orientation(s)
        print(
            "\n".join(
                H.r_tree(
                    U.UI(json_out=True),
                    {
                        "nodes": host.nodes_to_interface(
                            o, nodes, size=host.screen_size(s)
                        )
                        if o != 1
                        else nodes
                    },
                    host.CFG,
                )
            )
        )
        sys.exit(0)
    out = {
        "ok": True,
        "count": len(nodes),
        "visited": r.get("visited"),
        "run_ms": r.get("run_ms"),
        "queued_ms": r.get("queued_ms"),
        "truncated": r.get("truncated"),
        "windows": r.get("windows"),
    }
    # lab 4 L4-0131: the observer's bounded accessibility walk (slow containers skipped, per-read budget)
    out.update(
        {
            k: r[k]
            for k in (
                "ax_ms",
                "ax_skipped",
                "ax_budget_hit",
                "ax_slow",
                "ax_banded",
                "ax_band_skipped",
                "ax_band_fallback",
                "system_alert",
                "hosted",
                "hosted_placed",
                "hosted_occlusion",
                "hit_ms",
                "unhittable",
            )
            if r.get(k) is not None
        }
    )  # lab 2 t115: hit_ms, unhittable
    o = host.scene_orientation(s)  # lab 2 C119: frames and centres in interface points
    out["screen"] = list(host.interface_size(o))
    if r.get(
        "scrollers"
    ):  # perf(ax): the visible scroll views and where they are (what tap-label --scroll moves), in interface points
        out["scrollers"] = host.scrollers_to_interface(o, r["scrollers"])
    if o != 1:
        sz = host.screen_size(s)
        nodes = host.nodes_to_interface(o, nodes, size=sz)
        out["orientation"] = o
        out["windows"] = [
            dict(
                w,
                **(
                    {"f": host.rect_to_interface(o, list(w["f"]), size=sz)}
                    if isinstance(w, dict) and w.get("f")
                    else {}
                ),
            )
            if isinstance(w, dict)
            else w
            for w in cast(list[object], out.get("windows") or [])
        ] or out.get("windows")
    if True:  # lab 4 L4-0197: every read is kept as the baseline for the next --diff
        last = host.STATE / ("ui-tree-last-{}.json".format(s["id"]))
        prev = None
        if a.diff:
            try:
                prev = json.loads(last.read_text())
            except (OSError, ValueError):
                prev = None
        try:
            last.write_text(json.dumps(nodes))
        except OSError:
            pass
        if a.diff:
            if prev is None:
                out["diff"] = None
                out["note"] = (
                    "no earlier ui-tree read in this session: this read is the baseline (all nodes below)"
                )
            else:
                out["diff"] = host.tree_diff(prev, nodes)
                out["nodes_total"] = len(nodes)
                return out
    out["nodes"] = (
        sorted(host.compact(nodes), key=H.tree_label_order) if a.compact else nodes
    )
    return out


UI_TREE = Command(
    name="ui-tree",
    args_type=UiTreeArgs,
    handler=ui_tree,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="what is on screen: labelled elements with their tap centres (readable rows in a terminal or with --text; JSON in a pipe or with --json)",
    examples=(
        "frostline ui-tree",
        "frostline ui-tree --text   (readable rows also in a pipe: an agent's shell)",
        "frostline ui-tree --json | jq '.nodes[] | .label'",
    ),
    manifest_routes={
        "ui-tree": {
            "cli": ["ui-tree"],
            "scope": "drive",
            "pos": [],
            "flags": {"--all": "F", "--compact": "F", "--diff": "F"},
        }
    },
    manifest_verbs={
        "ui-tree": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.ui-tree.r_tree",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_ui.py",
            ],
            "policy": ["ui-tree", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class ShotArgs:
    name: str | None = flag(None, "name")


def shot(a: ShotArgs | argparse.Namespace, host: Host) -> Result | None:
    """Return the caller's saved first-screen screenshot for copying back after add."""
    member = None
    if USERS.multi_user():
        actor, service = USERS.read_actor()
        if actor is None:
            raise host.Fail(
                "permission",
                "Frostline could not resolve the account requesting this screenshot.",
            )
        if not service:
            member = actor
    assert a.name is not None  # required positional
    p = host.warm_shots_dir(member) / Path(a.name).name
    if p.suffix != ".png" or not p.is_file():
        raise host.Fail("not-found", f"no saved screenshot {p.name}")
    sys.stdout.buffer.write(p.read_bytes())
    sys.stdout.flush()
    return None


SHOT = Command(
    name="_shot",
    args_type=ShotArgs,
    handler=shot,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    manifest_verbs={
        "_shot": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_users.py",
            ],
            "policy": None,
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Internal entry point.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class EvidenceArgs:
    name: str | None = flag(None, "name")


def evidence(a: EvidenceArgs | argparse.Namespace, host: Host) -> Result | None:
    """lab 5 r9: the bytes of one file an unmet expectation saved in RUN/expect of the caller's session. The run directory is
    the service user's, so the path in the failure was one its caller could not open (canon, 4.37.5 r1; DOGFOOD-2 #11): the
    client copies the file next to the caller with this, as it does the first screen (_shot)."""
    assert a.name is not None  # required positional
    name = Path(a.name).name
    if not host.EVIDENCE_NAME.fullmatch(name):
        raise host.Fail("not-found", f"no expectation evidence {name}")
    p = Path(host.live_session()["run"]) / "expect" / name
    if p.is_symlink() or not p.is_file():
        raise host.Fail("not-found", f"no expectation evidence {name}")
    data = p.read_bytes()
    host.check_read_sources()
    sys.stdout.buffer.write(data)
    sys.stdout.flush()
    return None


EVIDENCE = Command(
    name="_evidence",
    args_type=EvidenceArgs,
    handler=evidence,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    manifest_verbs={
        "_evidence": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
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
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": None,
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Internal entry point.",
        }
    },
)

COMMANDS = (SCREENSHOT, STATS, LOOK, UI_TREE, SHOT, EVIDENCE)
