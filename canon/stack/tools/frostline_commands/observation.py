"""CLI declarations and effects for observation."""

import argparse
import hashlib
import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import cast

import frostline_errors as ERR
import frostline_human as H
import frostline_ui as U
import frostline_users as USERS

from .host import Host
from .interactive_specs import BLOB as BLOB
from .interactive_specs import ENROLL as ENROLL
from .interactive_specs import EVIDENCE as EVIDENCE
from .interactive_specs import LOOK as LOOK
from .interactive_specs import OWNER as OWNER
from .interactive_specs import SCREENSHOT as SCREENSHOT
from .interactive_specs import SHOT as SHOT
from .interactive_specs import STATS as STATS
from .interactive_specs import UI_TREE as UI_TREE
from .interactive_specs import EvidenceArgs as EvidenceArgs
from .interactive_specs import LookArgs as LookArgs
from .interactive_specs import ScreenshotArgs as ScreenshotArgs
from .interactive_specs import ShotArgs as ShotArgs
from .interactive_specs import StatsArgs as StatsArgs
from .interactive_specs import UiTreeArgs as UiTreeArgs
from .schema import Result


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


def look(a: LookArgs, host: Host) -> Result:
    raise host.Fail("usage", "direct look runs through the Go core")


def run_session_look(a: LookArgs | argparse.Namespace, host: Host) -> Result:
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


def ui_tree(a: UiTreeArgs | argparse.Namespace, host: Host) -> Result:
    s = host.live_session()
    r = host.get_tree(
        s,
        a.all,
        " hit" if getattr(a, "hit", False) else "",
        deadline=host.time.monotonic() + host.text_cmd_timeout(),
    )  # lab 2 t115: --hit = the hit pass on every node
    nodes = r.get("nodes", [])
    cut = H.tree_cut(r)  # soak 11-25 (B18): a cut list says so, in words an agent reads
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
                        else nodes,
                        "truncated_note": cut["note"] if cut else None,
                        "truncated_next": cut["next"] if cut else None,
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
                "cap_nodes",
                "cap_visited",
                "frontmost_nodes",
                "pruned",
            )
            if r.get(k) is not None
        }
    )  # lab 2 t115: hit_ms, unhittable
    if cut:
        out["truncated_note"], out["truncated_next"] = cut["note"], cut["next"]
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


def blob(_a: object, host: Host) -> Result | None:
    """_blob is served by frostline-core itself (a Go handler); the Python CLI never runs it."""
    raise host.Fail(
        "usage",
        "_blob is served by the box service (frostline-core), not by the frostline CLI.",
    )


def owner(_a: object, host: Host) -> Result | None:
    """_owner is served by frostline-core itself (a Go handler); the Python CLI never runs it."""
    raise host.Fail(
        "usage",
        "_owner is served by the box service (frostline-core), not by the frostline CLI.",
    )


def enroll(_a: object, host: Host) -> Result | None:
    """_enroll is served by frostline-core itself (a Go handler); the Python CLI never runs it."""
    raise host.Fail(
        "usage",
        "_enroll is served by the box service (frostline-core), not by the frostline CLI.",
    )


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
