"""CLI declarations and effects for conditions."""

import argparse
import json
import math
from dataclasses import dataclass

from .host import Host
from .schema import Command, Converter, Result, Route, flag

EXPECT_TIMEOUT_S = 10.0
LOOP_SHARE = 0.12  # a looping region may cover at most this share of the tiles
WAIT_STILL_S = 0.0  # dj-field B13 (#1313): a still screen is not a failure (a splash, a model turn): the timeout is honoured


@dataclass(frozen=True, slots=True)
class WaitArgs:
    cond: tuple[str, ...] | None = flag(
        None,
        "--for",
        dest="cond",
        nargs="+",
        required=True,
        metavar="CONDITION",
        help="first-ui | ready | device-gone | cache-ready | background-idle | quiet | run-done NAME | file PATH",
    )
    timeout: float = flag(
        300.0,
        "--timeout",
        convert=float,
        help="wall seconds (default 300); on timeout: exit 5 and the last thing seen",
    )
    hold: float | None = flag(
        None,
        "--hold",
        convert=float,
        help="with --for quiet: the box must stay quiet this many seconds in a row (the timeout covers the hold)",
    )


def wait(a: WaitArgs | argparse.Namespace, host: Host) -> Result:
    """tooling lane (audit row 3): frostline wait --for CONDITION [ARG] --timeout S (frostline_wait.py)"""
    import frostline_wait as FW

    try:
        cond, arg = FW.parse(a.cond)
    except FW.Usage as e:
        raise host.Fail("usage", str(e), next="frostline wait --help") from e

    if not math.isfinite(a.timeout) or a.timeout < 0:
        raise host.Fail(
            "usage", "--timeout must be a finite number of seconds, 0 or greater"
        )
    t_wait = host.time.time()
    progress = FW.Progress()
    hold = getattr(a, "hold", None)
    if hold is not None and (cond != "quiet" or not math.isfinite(hold) or hold < 0):
        raise host.Fail(
            "usage",
            "--hold S (seconds, 0 or more) goes with --for quiet",
            next="frostline wait --for quiet --hold 180",
        )
    quiet_hold = FW.Hold(hold or 0.0)

    def probe(cond: str, arg: str | None) -> tuple[bool, dict]:
        if cond == "file":
            return FW.check_file(arg)
        if cond in ("cache-ready", "background-idle", "quiet"):
            bg, sc = host._background_state(), host._shared_cache_state()
            seen = {
                "background": bg.get("job") or "idle",
                "eta_s": bg.get("eta_s"),
                "shared_cache": sc.get("background"),
                "last_launch": sc.get("last_launch"),
            }
            # lab 2 t142: a pass that outlived its eta showed "eta_s 0.0" until the wait's own timeout (1,200 s). The wait now
            # says how long it runs, who runs it, and stops at once when it is stalled.
            seen.update(
                {
                    k: bg[k]
                    for k in (
                        "since_s",
                        "overdue_s",
                        "holder_pid",
                        "holder_alive",
                        "holder_cpu_s",
                    )
                    if k in bg
                }
            )
            if cond == "cache-ready":
                ready = host._cache_ready(sc)
                if ready is None:
                    raise FW.Stop(
                        "this is the lab route: it has no shared-cache background build to wait for",
                        why="lab-route",
                    )
                if ready:
                    seen.update(
                        admitted_key=sc["admitted_key"],
                        background_running=bg.get("running", False),
                        background_queued=bg.get("queued", False),
                    )
                    return True, seen
                if not host._cache_build_running(bg) and not bg.get("queued"):
                    failed = sc.get("background") == "failed"
                    message = (
                        sc.get("note")
                        if failed
                        else "no shared-cache build is running or queued"
                    )
                    raise FW.Stop(
                        message or "shared-cache build failed",
                        why="cache-failed" if failed else "no-build",
                        shared_cache=sc,
                        next=sc.get("next") or host.CACHE_RETRY,
                    )
            why = progress.stalled(bg)
            if why:
                raise FW.Stop(
                    f"{why}: waiting longer will not change it",
                    why="stalled",
                    background=bg,
                    next="frostline ps   (what runs on this box); a launch does not need the pass: frostline up works now. "
                    "A stuck pass ends with its process: kill {} as the service user".format(
                        bg.get("holder_pid")
                    ),
                )
            if cond == "background-idle":
                return not bg.get("running") and not bg.get("queued"), seen
            if cond == "quiet":
                # the whole box: every background job of the kit (build, order pass, app registration, queued ones) and every
                # device (an order pass measures a box nobody else uses). A member sees counts, never another member's device.
                up = len(host._ps_sessions(include_internal=False))
                busy = [
                    x
                    for x in (
                        ("background job: {}".format(bg["job"]))
                        if bg.get("running")
                        else None,
                        ("a background job is queued: {}".format(bg["job"]))
                        if bg.get("queued")
                        else None,
                        (f"{int(up):d} device(s) up") if up else None,
                    )
                    if x
                ]
                done, held = quiet_hold.update(not busy, host.time.monotonic())
                seen.update(
                    devices_up=up, quiet=not busy, held_s=held, hold_s=quiet_hold.hold_s
                )
                if busy:
                    seen["busy"] = "; ".join(busy)
                return done, seen
            return False, seen
        if cond == "run-done":
            FRU, d, how, s = host._run_arg(arg)
            if not s:
                raise FW.Stop(
                    f"run {d.name} has no session record, so its end cannot be seen",
                    why="no-session-record",
                    next=f"frostline run show {d.name}",
                )
            alive = host.supervisor_alive(s)
            st = (
                s.get("state")
                if alive or s.get("state") in ("ended", "failed")
                else "orphaned"
            )
            return st in ("ended", "failed", "orphaned"), {
                "run": d.name,
                "state": st,
                "cause": s.get("reason"),
            }
        s = host.require_read(host.read_session(), host.DEVICE)
        alive = bool(s) and host.supervisor_alive(s)
        st = (s or {}).get("state")
        if cond == "device-gone":
            pid = host.app_pid(s) if s and s.get("frames") and alive else None
            return (not s or st in ("ended", "failed") or not alive) and not pid, {
                "state": st or "none",
                "supervisor_alive": alive,
                "app_pid": pid,
            }
        if (
            not s or st in ("ended", "failed") or not alive
        ):  # first-ui / ready on a device with nothing starting
            if (
                host.time.time() - t_wait < host.WAIT_GRACE_S
            ):  # MEASURED on lab-clean1: `up &` then `wait` saw the previous, ended session
                return False, {
                    "state": "no live session yet (last: %s)" % (st or "none")
                }
            msg, extra = host.ERR.no_session(
                s, alive, host.DEVICE, host.CU.session_limit(host.CANON)
            )
            raise FW.Stop(msg, **extra)
        seen = {
            "state": st,
            "first_ui": bool(s.get("first_ui")),
            "up_for_s": round(host.time.time() - s["t_up"], 1)
            if s.get("t_up")
            else None,
        }
        return (
            bool(s.get("first_ui")) or st == "ready"
        ) if cond == "first-ui" else st == "ready", seen

    # The monotonic loop bounds its sleeps. The CLI's hard timer also bounds a blocked cache probe.
    disarm = (
        host.G.arm("wait", a.timeout)
        if cond == "cache-ready"
        and a.timeout > 0
        and getattr(a, "deadline", None) is None
        else None
    )
    try:
        out = FW.wait(cond, arg, probe, a.timeout)
    except host.G.Expired:
        if disarm is None:
            raise
        raise host.Fail(
            "timeout",
            f"cache-ready did not happen within {a.timeout:g} s (wall time)",
            timeout_s=a.timeout,
            next=FW.NEXT[cond],
            **{"for": cond},
        ) from None
    finally:
        if disarm:
            disarm()
    if not out["ok"]:
        kind = (
            "timeout"
            if out.pop("error") == "timeout"
            else "stalled"
            if out.get("why") == "stalled"
            else (
                "no-session"
                if out.get("why")
                in (
                    "never-started",
                    "down",
                    "minutes",
                    "launch-failed",
                    "ended",
                    "supervisor-gone",
                )
                else "error"
            )
        )
        raise host.Fail(
            kind, out.pop("message"), **{k: v for k, v in out.items() if k != "ok"}
        )
    return out


WAIT = Command(
    name="wait",
    args_type=WaitArgs,
    handler=wait,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="block until something is true: first-ui, ready, device-gone, cache-ready, background-idle, quiet, run-done NAME, file PATH",
    examples=(
        "frostline wait --for ready --timeout 120",
        "frostline wait --for device-gone",
        "frostline wait --for cache-ready --timeout 1800",
        "frostline wait --for quiet --hold 180 --timeout 1200",
        "frostline wait --for run-done agent-20261117T224057-961439950",
        "frostline wait --for file /var/tmp/out/done.json --timeout 600",
    ),
    manifest_verbs={
        "wait": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:cache-ready/fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
            },
            "kit": [
                "frostline.py",
                "frostline_cliux.py",
                "frostline_commands/conditions.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_errors.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_wait.py",
            ],
            "policy": ["wait", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class WaitForArgs:
    label: str | None = flag(None, "label")
    gone: bool = flag(
        False,
        "--gone",
        action="store_true",
        help="wait until no visible node has the label",
    )
    contains: bool = flag(False, "--contains", action="store_true")
    exact: bool = flag(
        False,
        "--exact",
        action="store_true",
        help="match the whole label (the default; the opposite of --contains)",
    )
    timeout: float | str = flag(
        10.0,
        "--timeout",
        convert=Converter.DURATION,
        help="app seconds (default 10); wall:S = host seconds",
    )
    fail_if: tuple[str, ...] | None = flag(
        None,
        "--fail-if",
        action="append",
        metavar="LABEL",
        help="stop at once (exit 16) when a visible label contains this, "
        "e.g. the app's error text; repeat for more",
    )
    new: bool = flag(
        False,
        "--new",
        action="store_true",
        help="match only labels added since the last action, excluding typed text",
    )
    include_typed: bool = flag(
        False,
        "--include-typed",
        action="store_true",
        help="allow the input field to match the text just typed",
    )
    appear_within: str | None = flag(
        None,
        "--appear-within",
        help="with --gone, first require the label to appear within this app-time duration",
    )
    ignore_alerts: bool = flag(
        False,
        "--ignore-alerts",
        action="store_true",
        help="keep waiting through alerts and built-in error labels",
    )
    still_for: float | str = flag(
        WAIT_STILL_S,
        "--still-for",
        convert=Converter.DURATION,
        help="opt in: stop after this many app seconds of a still screen with the label absent (default off: wait the timeout)",
    )


def wait_for(a: WaitForArgs | argparse.Namespace, host: Host) -> Result:
    """wait until a label is on screen (or, with --gone, until it is not); returns the node. --timeout is app seconds."""
    s = host.live_session()
    n = host.session_time_scale(s)
    timeout = host.dur(a.timeout, "--timeout", "s", n=n)
    t0 = host.time.monotonic()
    deadline = t0 + timeout * n
    evidence = typed_evidence = None
    if getattr(a, "new", False):
        if getattr(a, "include_typed", False):
            raise host.Fail("usage", "--new and --include-typed cannot be combined")
        if a.gone:
            raise host.Fail(
                "usage",
                "--new checks for an appearing label; use --appear-within with --gone",
            )
        evidence = host.read_action_evidence(s)
        if not evidence or evidence.get("before") is None:
            raise host.Fail(
                "expectation",
                "no pre-action tree is available to check for a new label",
                next="frostline look",
            )
    elif not a.gone and not getattr(a, "include_typed", False):
        last = host.read_action_evidence(s) or {}
        if last.get("kind") == "type":
            typed_evidence = last
    tw = host.TreeWait(
        s, 0.25
    )  # lab 5 r5: the tree is read only when the display presented since the last read
    tw.capture_deadline = deadline
    watch = host.WaitWatch(getattr(a, "fail_if", None))
    stop_on_alert = not getattr(a, "ignore_alerts", False)
    still_limit = host.dur(
        getattr(a, "still_for", WAIT_STILL_S), "--still-for", "s", n=n
    )
    appear = getattr(a, "appear_within", None)
    if appear is not None and not a.gone:
        raise host.Fail("usage", "--appear-within is for a --gone wait")
    appear_by = (
        min(deadline, t0 + host.dur(appear, "--appear-within", "s", n=n) * n)
        if appear is not None
        else None
    )
    seen = False
    tree = None
    missing = (
        "no new visible node labelled"
        if evidence is not None
        else "no visible node labelled"
    )
    while True:
        if host.time.monotonic() < deadline:
            try:
                tree = tw.read()
            except host.Fail as error:
                if error.kind != "timeout" or host.time.monotonic() < deadline:
                    raise
        nodes = (tree or {}).get("nodes", [])
        polls = tw.reads
        hits = host.match(
            host.fresh_nodes(nodes, evidence) if evidence is not None else nodes,
            a.label,
            a.contains,
        )
        echo_only = False
        if hits and typed_evidence and typed_evidence.get("typed_scope"):
            orient = host.scene_orientation(s)
            upright = host.nodes_to_interface(orient, hits)
            upright_all = host.nodes_to_interface(orient, nodes)
            kept = [
                original
                for original, node in zip(hits, upright, strict=False)
                if not host.is_typed_echo(
                    node, typed_evidence, a.label, a.contains, nodes=upright_all
                )
            ]
            echo_only = not kept
            hits = kept
        failed = watch.see(nodes)
        seen = seen or bool(hits)
        waited = round((host.time.monotonic() - t0) / n, 1)
        want = ("%r to go" if a.gone else "%r") % a.label
        visible = [x["label"] for x in host.compact(nodes)][:40]
        hint = watch.alert_hint(nodes) if stop_on_alert else ()
        if not hint:
            watch.checked_alert = ()
        builtin = next(
            (name for _, name in hint if host.WAIT_FAILURE_PREFIXES.search(name)), None
        )
        if failed or builtin or (hint and hint != watch.checked_alert):
            alerts, appeared, line, nxt = host.wait_alert_extra(
                s, nodes, watch, deadline=deadline
            )
            watch.checked_alert = hint
            if failed or builtin or alerts:
                blocker = failed[1] if failed else builtin
                reason = line if alerts else f"{blocker!r} is on screen"
                extra = {"failed_on": blocker} if blocker else {}
                if failed:
                    extra["fail_if"] = failed[0]
                raise host.Fail(
                    "expectation",
                    f"stopped waiting for {want} after {waited:.1f} s: {reason}",
                    waited_s=waited,
                    stopped_early=True,
                    alerts=alerts,
                    appeared=appeared,
                    visible=visible,
                    polls=polls,
                    checks=tw.checks,
                    next=nxt or "frostline look",
                    **extra,
                )
        if hits and not a.gone:
            hits = host.nodes_to_interface(
                host.scene_orientation(s), hits, size=host.screen_size(s)
            )
            h = next(
                (node for node in reversed(hits) if node.get("synthetic") == "hosted"),
                hits[0],
            )
            node = {
                "i": h["i"],
                "label": h.get("label") or h.get("text"),
                "c": h.get("c"),
                "f": h.get("f"),
                "cls": h.get("cls"),
                "button": h.get("button", False),
            }
            if host.GFLAGS["verbose"]:
                from frostline_look import hosted_owner

                node.update(hosted_owner(h))
            answer = {
                "ok": True,
                "label": a.label,
                "polls": polls,
                "checks": tw.checks,
                "node": node,
                "matches": len(hits),
            }
            if (
                typed_evidence
                and not typed_evidence.get("typed_scope")
                and host.GFLAGS["verbose"]
            ):
                answer["typed_echo"] = "field evidence was unavailable"
            return answer
        if tree is not None and a.gone and not hits and (seen or appear_by is None):
            answer = {
                "ok": True,
                "label": a.label,
                "gone": True,
                "seen": seen,
                "polls": polls,
                "checks": tw.checks,
            }
            if not seen:
                answer["note"] = (
                    "label was never seen; use appear_within to require a transition"
                )
            return answer
        if (
            a.gone
            and not seen
            and appear_by is not None
            and host.time.monotonic() >= appear_by
        ):
            raise host.Fail(
                "timeout",
                f"{a.label!r} did not appear before the appearance deadline",
                seen=False,
                polls=polls,
                checks=tw.checks,
                visible=[x["label"] for x in host.compact(nodes)][:40],
                next="frostline look",
            )
        if host.time.monotonic() >= deadline:
            alerts, appeared, line, nxt = host.wait_alert_extra(
                s, nodes, watch, deadline=deadline
            )
            more = (
                {"alerts": alerts, "appeared": appeared} if (alerts or appeared) else {}
            )
            if a.gone:
                raise host.Fail(
                    "timeout",
                    "{!r} is still on screen after {:.1f} s{}".format(
                        a.label, timeout, ("; " + line) if line else ""
                    ),
                    polls=polls,
                    checks=tw.checks,
                    **more,
                    next=nxt
                    or f"frostline wait-for {json.dumps(a.label)!s} --gone --timeout {int(max(2 * timeout, 10)):d}   (longer), or frostline screenshot to see why",
                )
            if echo_only and not line:
                line, nxt = host.typed_wait_failure(a.label, a.contains)
                more["typed_echo_only"] = True
            hints = (
                host.wait_label_hints(nodes, a.label, a.contains)
                if evidence is None and not nxt
                else {}
            )
            hints.setdefault(
                "next",
                nxt
                or (
                    "frostline look"
                    if evidence is not None
                    else f"frostline wait-for {json.dumps(a.label)!s} --contains --timeout {int(max(2 * timeout, 10)):d}, or tap --text {json.dumps(a.label)!s} (OCR) if it is drawn but not in the tree"
                ),
            )
            suggestion = (
                " Did you mean {!r}?".format(hints["near_matches"][0])
                if hints.get("near_matches")
                else ""
            )
            raise host.Fail(
                "timeout",
                "{} {!r} after {:.1f} s{}{}".format(
                    missing,
                    a.label,
                    timeout,
                    ("; " + line) if line else "",
                    suggestion,
                ),
                polls=polls,
                checks=tw.checks,
                visible=visible,
                **more,
                **hints,
            )
        if not a.gone and still_limit and tw.fresh:
            still_s = watch.still_for(nodes, host.present_count(s)) / n
            if still_s >= still_limit:
                if echo_only:
                    line, nxt = host.typed_wait_failure(a.label, a.contains)
                    raise host.Fail(
                        "expectation",
                        line,
                        stopped_early=True,
                        waited_s=waited,
                        still_s=round(still_s, 1),
                        polls=polls,
                        checks=tw.checks,
                        visible=visible,
                        typed_echo_only=True,
                        next=nxt,
                    )
                hints = (
                    host.wait_label_hints(nodes, a.label, a.contains)
                    if evidence is None
                    else {}
                )
                hints.setdefault("next", "frostline look")
                suggestion = (
                    " Did you mean {!r}?".format(hints["near_matches"][0])
                    if hints.get("near_matches")
                    else ""
                )
                raise host.Fail(
                    "expectation",
                    f"{missing} {a.label!r} and the screen has been still for {still_s:.1f} s{suggestion}",
                    stopped_early=True,
                    waited_s=waited,
                    still_s=round(still_s, 1),
                    polls=polls,
                    checks=tw.checks,
                    visible=visible,
                    **hints,
                )
        poll_until = appear_by if appear_by is not None and not seen else deadline
        tw.pause(poll_until - host.time.monotonic())


WAIT_FOR = Command(
    name="wait-for",
    args_type=WaitForArgs,
    handler=wait_for,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="wait until a label is on screen (or --gone); returns its node",
    examples=(
        'frostline wait-for "Done" --timeout 10',
        'frostline wait-for "Loading" --gone',
    ),
    manifest_verbs={
        "wait-for": {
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
                "frostline_commands/conditions.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_look.py",
                "frostline_parser.py",
            ],
            "policy": ["wait-for", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


def _rect_arg(v: str) -> list[int]:
    """X,Y,W,H in interface points"""
    try:
        r = [int(float(x)) for x in str(v).split(",")]
    except ValueError:
        r = []
    if len(r) != 4 or r[2] <= 0 or r[3] <= 0:
        raise argparse.ArgumentTypeError(
            f"a rectangle is X,Y,W,H in points, e.g. 0,100,402,300 (got {v!r})"
        )
    return r


@dataclass(frozen=True, slots=True)
class WaitStableArgs:
    ms: float | str = flag(
        1000,
        "ms",
        convert=Converter.MILLISECONDS,
        nargs="?",
        help="the frame must stay the same this long: ms of app time (default 1000)",
    )
    timeout: float | str = flag(
        15,
        "--timeout",
        convert=Converter.DURATION,
        help="app seconds (default 15); wall:S = host seconds",
    )
    whole: bool = flag(
        False,
        "--whole",
        action="store_true",
        help="require every pixel, including the status bar, to stay unchanged for MS (unless limited by a region or mask)",
    )
    or_after: float | str | None = flag(
        None,
        "--or-after",
        convert=Converter.DURATION,
        metavar="S",
        help="stop waiting after S app seconds and answer ok with still: false and what is moving (where, how "
        "much of the screen, which labels), instead of failing at --timeout",
    )
    region: tuple[list[int], ...] | None = flag(
        None,
        "--region",
        convert=_rect_arg,
        action="append",
        metavar="X,Y,W,H",
        help="watch only this rectangle, in points (repeatable; counted in screen tiles of about 67 x 64 points)",
    )
    ignore: tuple[list[int], ...] | None = flag(
        None,
        "--ignore",
        convert=_rect_arg,
        action="append",
        metavar="X,Y,W,H",
        help="do not watch this rectangle: a video, a map, a looping animation (repeatable)",
    )
    allow_moving: float | None = flag(
        None,
        "--allow-moving",
        convert=float,
        metavar="PCT",
        help="this share of the screen may keep moving while the rest is still (default %g)"
        % (LOOP_SHARE * 100),
    )


def wait_stable(a: WaitStableArgs | argparse.Namespace, host: Host) -> Result:
    s = host.live_session()
    host._raise_if_app_exited(s)
    observed_pid = host.app_pid(s)
    n = host.session_time_scale(
        s
    )  # lab 3 v61 L3-0331: MS and --timeout are app time; on the host they last N times longer
    ms, timeout = (
        host.dur(a.ms, "stable for", "ms", n=n),
        host.dur(a.timeout, "--timeout", "s", n=n),
    )
    or_after = getattr(a, "or_after", None)
    if or_after is not None:
        or_after = host.dur(or_after, "--or-after", "s", n=n)
    # lab 5 r6 (dogfood 1 item 12: wait-stable timed out on spinners 4 of 4): still = every tile unchanged for MS, or only
    # a small region (a spinner, a caret, a looping banner) still moving while the rest has been still for MS and >= 1 s.
    # --whole without a region mask counts every pixel, including the status bar.
    # lab 5 r9 (lab 4: 67 fixed waits left on screens that never settle: game menus, maps, onboarding loops): --region /
    # --ignore choose what is watched, --allow-moving PCT how much may keep moving, and --or-after S ends the wait with
    # ok and still: false, saying what moves, where a timeout failure told the flow nothing it could act on.
    sz = host.screen_size(s)
    watch = None
    regions = getattr(a, "region", None)
    if regions:
        watch = set().union(*(host.tiles_in(r, size=sz) for r in regions))
    for r in getattr(a, "ignore", None) or ():
        watch = (
            watch if watch is not None else set(range(host.TILE_COLS * host.TILE_ROWS))
        ) - host.tiles_in(r, size=sz)
    if watch is not None and not watch:
        raise host.Fail(
            "usage",
            f"--region / --ignore leave nothing to watch (the grid is {int(host.TILE_COLS):d} x {int(host.TILE_ROWS):d} tiles below the status bar)",
            next="frostline wait-stable 500 --region 0,100,402,300",
        )
    allow_moving = getattr(a, "allow_moving", None)
    share = (
        LOOP_SHARE
        if allow_moving is None
        else max(0.0, min(100.0, allow_moving)) / 100.0
    )
    limit = timeout if or_after is None else or_after
    whole = getattr(a, "whole", False)
    # active-density r7: the wait reads pixels (what the eye sees, a spinner included): one requested frame per poll, at most
    # SETTLE_PIXEL_HZ a second, nothing drawn once it ends; without an answered frame it is the signal-only wait
    w = host.watch_screen(
        s,
        ms / 1000.0,
        limit,
        loops=not whole,
        watch=watch,
        loop_share=share,
        early_regions=not whole and getattr(a, "allow_moving", None) is None,
        full_frame=whole and watch is None,
        pixels=True,
    )
    host._raise_if_app_exited(s)
    if observed_pid is not None and host.app_pid(s) is None:
        raise host.Fail(
            "gone",
            "the app exited while waiting for the screen to settle",
            why="app-exited",
            next="frostline doctor --last",
        )
    if w["settled"] or w.get("regional"):
        stable_ms = ms
        if w.get("regional"):
            stable_ms = host.LOOP_HOLD_S * 1000 if w["settled"] else 0
        out = {
            "ok": True,
            "still": w["settled"],
            "stable_ms": round(stable_ms * n),
            "changes": w["changes"],
            "waited_ms": w["app_ms"],
            "activity": host.present_count(s),
        }
        if n > 1:
            out.update(stable_app_ms=round(stable_ms), waited_wall_ms=w["wall_ms"])
        if w["animating"]:
            out.update(host._moving_report(s, w, watch))
            out["still"] = bool(out["still_region"])
            out["note"] = (
                "check still_region before tapping. --whole waits for every pixel"
                if out["still"]
                else "motion covers the watched area"
            )
        return out
    m = host._moving_report(s, w, watch)
    if or_after is not None:
        out = dict(
            {
                "ok": True,
                "still": False,
                "changes": w["changes"],
                "waited_ms": w["app_ms"],
            },
            **m,
        )
        if n > 1:
            out["waited_wall_ms"] = w["wall_ms"]
        out["note"] = (
            f"still animating after {or_after:g} s of app time: {host._moving_words(m, watch is not None)}"
        )
        return out
    nxt = f"frostline wait-stable {int(ms):d} --or-after 5   (go on after 5 s and learn what moves)"
    if m.get("animating") and m["moving_pct"] <= 50:
        nxt += ", or --ignore {}".format(",".join(str(v) for v in m["animating"]))
    raise host.Fail(
        "timeout",
        f"the screen did not settle for {int(ms):d} ms within {timeout:.1f} s of app time ({int(w['changes']):d} changes): {host._moving_words(m, watch is not None)!s}",
        changes=w["changes"],
        why="stability-timeout",
        next=nxt + ", or frostline wait-for LABEL --timeout 20",
        **m,
    )


WAIT_STABLE = Command(
    name="wait-stable",
    args_type=WaitStableArgs,
    handler=wait_stable,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    manifest_verbs={
        "wait-stable": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.wait-stable.<lambda>",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/conditions.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["wait-stable", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class WaitHomeArgs:
    timeout: float | str = flag(
        60,
        "--timeout",
        convert=Converter.DURATION,
        help="app seconds (default 60); wall:S = host seconds",
    )


def wait_home(a: WaitHomeArgs | argparse.Namespace, host: Host) -> Result:
    s = host.live_session()
    timeout = host.dur(a.timeout, "--timeout", "s", n=host.session_time_scale(s))
    w = host.watch_home(s, timeout * host.session_time_scale(s))  # lab 3 v61 L3-0331
    if w.ready() is None:
        raise host.Fail("timeout", f"home not detected within {timeout:.0f} s")
    return {
        "ok": True,
        "by": getattr(w, "by", None)
        or ("tree" if w.tree and (not w.pixel or w.tree <= w.pixel) else "pixel"),
    }


WAIT_HOME = Command(
    name="wait-home",
    args_type=WaitHomeArgs,
    handler=wait_home,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    manifest_verbs={
        "wait-home": {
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
                "frostline_commands/conditions.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["wait-home", "free"],
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Reference surface outside the agent quickstart.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class ExpectArgs:
    visible: tuple[str, ...] | None = flag(
        None,
        "--visible",
        action="append",
        metavar="LABEL",
        help="this label is on screen (repeatable)",
    )
    gone: tuple[str, ...] | None = flag(
        None,
        "--gone",
        action="append",
        metavar="LABEL",
        help="this label is not on screen (repeatable)",
    )
    pixel: tuple[str, ...] | None = flag(
        None,
        "--pixel",
        action="append",
        metavar="COND",
        help="a colour test in display points, for screens without labels (a map, a game, a canvas): X,Y=RRGGBB = that "
        "point is that colour; X,Y,W,H=RRGGBB@P = at least P %% of the region is (default 50); ~T = per-channel "
        "tolerance (default 24); != = is not. Repeatable. Example: --pixel 0,300,402,300=ff3b30~40@1",
    )
    change: bool = flag(
        False,
        "--change",
        action="store_true",
        help="the screen changes (pixels) from now",
    )
    navigated: bool = flag(
        False,
        "--navigated",
        action="store_true",
        help="another screen than now: most visible labels are different",
    )
    contains: bool = flag(
        False, "--contains", action="store_true", help="labels match as substrings"
    )
    timeout: float | str | None = flag(
        None,
        "--timeout",
        convert=Converter.DURATION,
        help=f"app seconds (default {EXPECT_TIMEOUT_S:g}); wall:S = host seconds",
    )
    step: str | None = flag(None, "--step", help="a name for this step in the failure")


def expect(a: ExpectArgs | argparse.Namespace, host: Host) -> Result:
    """frostline expect: stop a drive here unless the screen is what the next step assumes (see Expect)"""
    pixel = getattr(a, "pixel", None)
    if not (a.visible or a.gone or a.change or a.navigated or pixel):
        raise host.Fail(
            "usage",
            "expect what? --visible LABEL, --gone LABEL, --pixel X,Y=RRGGBB, --change or --navigated",
            next='frostline expect --visible "Done" --timeout 20 --step save',
        )
    sz0 = host.screen_size(host.read_session())
    for t in pixel or ():
        host.pixel_spec(
            t, size=sz0
        )  # a mistyped condition is a usage error before any device is asked
    e = host.Expect(
        host.live_session(),
        a.visible,
        a.gone,
        a.change,
        a.navigated,
        a.timeout,
        a.step,
        a.contains,
        pixel,
    ).arm()
    return dict(e.check(), ok=True)


EXPECT = Command(
    name="expect",
    args_type=ExpectArgs,
    handler=expect,
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="stop a drive here unless the screen is what the next step assumes (exit 16, screenshot + tree)",
    examples=(
        'frostline expect --visible "24 events nearby" --timeout 30 --step feed-loaded',
        'frostline expect --gone "Loading" --timeout 20',
        "frostline tap 64 230 --expect-change --step open-result   (the same check on an action)",
    ),
    manifest_verbs={
        "expect": {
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
                "frostline_commands/conditions.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["expect", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


COMMANDS = (
    WAIT,
    WAIT_FOR,
    WAIT_STABLE,
    WAIT_HOME,
    EXPECT,
)
