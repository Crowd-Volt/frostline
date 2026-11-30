"""CLI declarations and effects for observation."""

import argparse
import os
import sys
from pathlib import Path

import frostline_users as USERS

from .host import Host
from .interactive_specs import BLOB as BLOB
from .interactive_specs import ENROLL as ENROLL
from .interactive_specs import EVIDENCE as EVIDENCE
from .interactive_specs import LOOK as LOOK
from .interactive_specs import OWNER as OWNER
from .interactive_specs import SCREENSHOT as SCREENSHOT
from .interactive_specs import SESSION as SESSION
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


def stats(a: StatsArgs | argparse.Namespace, host: Host) -> Result:
    """tooling lane (audit row 8): one measured window: the app's frame rate where it can be known (Metal layer frame
    statistics), what the screen and the compositor did (labelled as such), and memory and CPU of every process of the device"""
    import frostline_sessions as S
    import frostline_stats as ST

    if not 0.2 <= a.seconds <= 600:
        raise host.Fail("usage", "--seconds takes 0.2 to 600 (wall seconds)")
    s = host.live_session(need_ready=False)
    prefix = str(s.get("prefix") or "")
    pids = sorted(r["pid"] for r in S.scan() if prefix and r.get("prefix") == prefix)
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


def core_only(a: argparse.Namespace, host: Host) -> Result:
    """look, screenshot, ui-tree, wait-for, wait-stable, expect, logs and report are served by the Go core; this CLI only declares their arguments."""
    raise host.Fail(
        "usage",
        "look, screenshot, ui-tree, wait-for, wait-stable, expect, logs and report run through the Go core",
        next="use the installed frostline command",
    )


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


def session(_a: object, host: Host) -> Result | None:
    """_session is served by frostline-core itself (a Go handler); the Python CLI never runs it."""
    raise host.Fail(
        "usage",
        "_session is served by the box service (frostline-core), not by the frostline CLI.",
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
