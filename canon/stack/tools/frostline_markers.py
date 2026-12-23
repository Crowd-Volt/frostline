"""Stack markers: class and notification names that the kit's shipped extensions contribute to core's generic heuristics.

Core knows the heuristics (a text field whose script sets its value back is typed one acknowledged key at a time; an app that
mounts its content after the native tree settles is ready when it says so; an in-app error overlay is an alert; some log
prefixes are the app's own)
but no stack's names. A shipped extension names them in `libexec/frostline/<name>/markers.json` of the kit (source tree:
`canon/extensions/<name>/markers.json`):

    {"controlled_field_class_prefixes": ["Prefix"],          # responder classes typed by acknowledged keys
     "alert_classes": ["OverlayView"],                         # tree classes that are an in-app alert
     "app_log_prefixes": ["Prefix"],                           # NSLog message prefixes that are the app's own
     "deferred_content": [{"classes": ["RootView"],            # an app that registers one of these classes ...
                           "content": "ContentDidAppear",      # ... is ui-ready after this notification (and content)
                           "loaded": "ScriptDidLoad",         # optional: a milestone only
                           # optional: how such an app is told which content to fetch. It shows a screen of its own while it
                           # asks for it: started with one of these arguments, or it holds this class and this user default
                           "given": {"args": ["--url"], "again": {"class": "Launcher", "default": "launcher.last"}},
                           "ready_hold": {"milestone": "content-did-appear", "quiet_s": 2, "cap_s": 30}}]}

Only files the kit installed are read (installed: owned by root, not writable by group or others; never through a symlink).
Unknown keys are ignored; a file that does not fit is skipped whole. Nothing here runs extension code.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

MAX_BYTES = 64 * 1024
HOLD_QUIET_S, HOLD_CAP_S, HOLD_MAX_S = 2.0, 30.0, 120.0
MILESTONE_RX = re.compile(r"[a-z][a-z0-9-]{0,63}")
ARG_RX = re.compile(r"--?[A-Za-z][A-Za-z0-9_-]{0,63}")
DEFAULT_RX = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,127}")
NAME_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_$.]{0,127}$")
LIST_KEYS = ("controlled_field_class_prefixes", "alert_classes", "app_log_prefixes")
KIT_ROOT = Path(__file__).resolve().parents[2]


def _root_owned(st: os.stat_result, path: Path) -> bool:
    if st.st_uid == 0:
        return True
    import frostline_config

    return bool(frostline_config.store_trust().root_owned(st, path))


def _read(path: Path, installed: bool) -> dict | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_BYTES:
            return None
        if installed and (not _root_owned(st, path) or st.st_mode & 0o022):
            return None
        if not installed and st.st_uid not in (0, os.getuid()):
            return None
        data = json.loads(os.read(fd, MAX_BYTES + 1))
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)
    return data if isinstance(data, dict) else None


def _names(value: object) -> list[str]:
    if not isinstance(value, list) or not all(
        isinstance(v, str) and NAME_RX.match(v) for v in value
    ):
        raise ValueError
    return list(value)


def _given(value: object) -> tuple[list[str], str]:
    """(launch arguments, `Class=default` or nothing)"""
    if not isinstance(value, dict):
        raise ValueError
    args, again = value.get("args", []), value.get("again")
    if not isinstance(args, list) or not all(
        isinstance(a, str) and ARG_RX.fullmatch(a) for a in args
    ):
        raise ValueError
    said = ""
    if again is not None:
        if not isinstance(again, dict):
            raise ValueError
        default = again.get("default")
        if not isinstance(default, str) or not DEFAULT_RX.fullmatch(default):
            raise ValueError
        said = f"{_names([again.get('class')])[0]}={default}"
    return list(args), said


def _valid(doc: dict) -> dict:
    out: dict = {key: _names(doc.get(key, [])) for key in LIST_KEYS}
    deferred = []
    for entry in doc.get("deferred_content", []):
        if not isinstance(entry, dict):
            raise ValueError
        item = {
            "classes": _names(entry.get("classes")),
            "content": _names([entry.get("content")])[0],
        }
        if entry.get("loaded") is not None:
            item["loaded"] = _names([entry["loaded"]])[0]
        if entry.get("given") is not None:
            item["given"] = _given(entry["given"])
        if (hold := entry.get("ready_hold")) is not None:
            if not isinstance(hold, dict):
                raise ValueError
            milestone = hold.get("milestone")
            if not isinstance(milestone, str) or not MILESTONE_RX.fullmatch(milestone):
                raise ValueError
            quiet = hold.get("quiet_s", HOLD_QUIET_S)
            cap = hold.get("cap_s", HOLD_CAP_S)
            if (
                type(quiet) not in (float, int)
                or type(cap) not in (float, int)
                or not 0 < quiet <= cap <= HOLD_MAX_S
            ):
                raise ValueError
            item["ready_hold"] = {
                "milestone": milestone,
                "quiet_s": float(quiet),
                "cap_s": float(cap),
            }
        if not item["classes"]:
            raise ValueError
        deferred.append(item)
    out["deferred_content"] = deferred
    return out


def candidates(root: Path = KIT_ROOT) -> list[tuple[Path, bool]]:
    """(markers file, installed) pairs: the kit's shipped extensions, or the source tree's extensions"""
    shipped = root / "libexec" / "frostline"
    if shipped.is_dir():
        return [(p, True) for p in sorted(shipped.glob("*/markers.json"))]
    return [(p, False) for p in sorted((root / "extensions").glob("*/markers.json"))]


_CACHE: dict[str, dict] = {}


def load(root: Path = KIT_ROOT) -> dict:
    key = str(root)
    if key in _CACHE:
        return _CACHE[key]
    merged = {k: [] for k in LIST_KEYS}
    merged["deferred_content"] = []
    for path, installed in candidates(root):
        doc = _read(path, installed)
        try:
            valid = _valid(doc) if doc is not None else None
        except (TypeError, ValueError, IndexError):
            valid = None
        if valid is None:
            continue
        for k in LIST_KEYS:
            merged[k].extend(v for v in valid[k] if v not in merged[k])
        merged["deferred_content"].extend(valid["deferred_content"])
    _CACHE[key] = merged
    return merged


def deferred_content_env(markers: dict) -> str:
    """the observer's FROSTLINE_DEFERRED_CONTENT: one `Class,Class;ContentNotification;LoadedNotification;--arg,--arg;Class=default`
    group per entry, groups joined by `|`"""
    out = []
    for e in markers.get("deferred_content", []):
        args, again = e.get("given") or ([], "")
        out.append(
            ";".join(
                (
                    ",".join(e["classes"]),
                    e["content"],
                    e.get("loaded", ""),
                    ",".join(args),
                    again,
                )
            ).rstrip(";")
        )
    return "|".join(out)
