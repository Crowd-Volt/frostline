"""dj-field B2: a device label is display metadata of one live session (REVIEW-DESIGN-dj-forward-names.md).

`up --label rt1` stores the label in that session's record only, so a failed start, a crash, `down` and the next session on
the device never inherit it. A label never selects a device: every command still takes the canonical `--device` name, and
every output keeps the canonical name in `device` with the label beside it in `label`. A label that reads like a device name
(a numbered device, an agent-session or slot name, a reserved name, or any device of the account) is refused, so a label
cannot impersonate a device in a listing; the live sessions do not share a label.
"""

import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

import frostline_names as NAMES

LABEL_LIMIT = 24
LABEL_RE = rf"[0-9A-Za-z][0-9A-Za-z._ -]{{0,{LABEL_LIMIT - 1}}}"


def canonical_names(devices_dir: Path) -> set[str]:
    """every device name in use or reserved, lower-cased"""
    names = set(NAMES.RESERVED)
    try:
        names.update(p.name for p in devices_dir.iterdir())
    except OSError:
        pass
    return {n.lower() for n in names}


def label_error(
    label: object,
    devices_dir: Path,
    live_labels: Iterable[str],
) -> str | None:
    """None when LABEL may be set on the new session, else a sentence. LIVE_LABELS: the labels of the live sessions other than
    this one, read under the same lock that writes this session."""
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
        low in canonical_names(devices_dir)
        or re.fullmatch(NAMES.SLOT_RE, low)
        or re.fullmatch(NAMES.SESSION_DEVICE_RE, low)
    ):
        return f"label {label} reads like a device name; pick a label no device has (it is shown beside the device name)"
    if any((lb or "").lower() == low for lb in live_labels):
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


def live_labels(
    sessions: Mapping[str, dict[str, Any]],
    alive: Callable[[dict[str, Any]], bool],
    this_device: str | None,
) -> list[str]:
    """the label of every live labelled session in SESSIONS (stored records by device key) except THIS_DEVICE's own record"""
    return [
        s["label"]
        for key, s in sessions.items()
        if key != this_device and shown(s) and alive(s)
    ]
