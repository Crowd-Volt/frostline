"""dj-field B2: a device label is display metadata of one live session (REVIEW-DESIGN-dj-forward-names.md).

`up --label rt1` stores the label in that session's record only, so a failed start, a crash, `down` and the next session on
the device never inherit it. A label never selects a device: every command still takes the canonical `--device` name, and
every output keeps the canonical name in `device` with the label beside it in `label`. A label that reads like a device name
(any member's default, numbered or tool device, an agent-session or slot name, a reserved name, or any device on the box) is
refused, so a label cannot impersonate a device in a listing; one owner's live sessions do not share a label.
"""

import json
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import frostline_users as USERS

LABEL_LIMIT = 24
LABEL_RE = rf"[0-9A-Za-z][0-9A-Za-z._ -]{{0,{LABEL_LIMIT - 1}}}"


def canonical_names(devices_dir: Path, members: list[str] | None = None) -> set[str]:
    """every device name in use or reserved on this box, lower-cased"""
    ms = USERS.members() if members is None else members
    names = set(USERS.RESERVED)
    for m in ms:
        names.update(USERS.own_devices(m, ms))
        tool = USERS.tool_device(m)
        if tool:
            names.add(tool)
    try:
        names.update(p.name for p in devices_dir.iterdir())
    except OSError:
        pass
    return {n.lower() for n in names}


def label_error(
    label: object,
    devices_dir: Path,
    owner: str | None,
    live_rows: Iterable[tuple[str | None, str]],
    members: list[str] | None = None,
) -> str | None:
    """None when LABEL may be set on OWNER's new session, else a sentence. LIVE_ROWS: (owner, label) of the live sessions
    other than this one, read under the same lock that writes this session."""
    if (
        not isinstance(label, str)
        or not re.fullmatch(LABEL_RE, label)
        or label != label.strip()
    ):
        return (
            f"a label is 1 to {LABEL_LIMIT} characters: letters, digits, space, dot, underscore or hyphen, starting "
            "with a letter or digit"
        )
    low = label.lower()
    if (
        low in canonical_names(devices_dir, members)
        or re.fullmatch(USERS.SLOT_RE, low)
        or re.fullmatch(USERS.SESSION_DEVICE_RE, low)
    ):
        return f"label {label} reads like a device name; pick a label no device has (it is shown beside the device name)"
    if any(o == owner and (lb or "").lower() == low for o, lb in live_rows):
        return f"label {label} is already on another live device of yours"
    return None


def shown(session: object, *, alive: bool = True) -> str | None:
    """the label of a live session record, else None"""
    if (
        not alive
        or not isinstance(session, dict)
        or session.get("state") in ("ended", "failed", "orphaned")
    ):
        return None
    label = session.get("label")
    return label if isinstance(label, str) else None


def live_rows(
    paths: Iterable[Path],
    owner_of: Callable[[Path], str | None],
    alive: Callable[[dict[str, Any]], bool],
    this_device: str | None,
) -> list[tuple[str | None, str]]:
    """(owner, label) of every live labelled session in PATHS (session.json files) except THIS_DEVICE's own record"""
    out = []
    for p in paths:
        if p.parent.name == this_device:
            continue
        try:
            s = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if shown(s) and alive(s):
            out.append((owner_of(p.parent), s["label"]))
    return out
