#!/usr/bin/env python3
"""frostline_names.py: what a device name is, and which verbs are the core's own steps.

Every account runs its own core and its own devices (tenancy P3, canon/docs/ARBITER.md): a device name is the account's own, so
the rules here are only about spelling and about the names the runtime keeps for itself. Who may use a box and how many devices
each account may run is the arbiter's (frostline_arbiter.py, a set of operations of the namespace service)."""

import functools
import json
import re
from pathlib import Path
from typing import Any

DEVICE_NAME_LIMIT = 16
DEVICE_RE = rf"[0-9A-Za-z][0-9A-Za-z-]{{0,{DEVICE_NAME_LIMIT - 1}}}"
SLOT_RE = r"[dt][0-9]{1,2}"  # `up --device auto` / `test` slots
SESSION_DEVICE_RE = r"a-[0-9A-Za-z][0-9A-Za-z-]{0,13}"  # an agent session's device (frostline_session.py)
OTHER_IOS = ".ios-"  # behind a device's name in the folder of what its apps save under another iOS than the default one
RESERVED = {"bgcache", "bgls", "auto", "default"}
GATE_ENV = "FROSTLINE_GATED"  # set by the top-level CLI for its children: a command that carries it is a step of another command


def device_name_error(name: object, *, allow_auto: bool = True) -> str | None:
    if name is None or name == "":
        return None
    if name == "auto":
        return None if allow_auto else "--device auto is for up; name the device"
    if not isinstance(name, str):
        return "device must be a name or auto"
    if not re.fullmatch(DEVICE_RE, name):
        return (
            f"device must match {DEVICE_RE}: at most {DEVICE_NAME_LIMIT} characters (got {len(name)}), starting with an ASCII "
            "letter or digit; the rest may also include hyphens"
        )
    return None


@functools.cache
def catalog() -> dict[str, Any]:
    """verbs.json, the kit's one catalog of verbs. Reading it is 3 ms of every start of the CLI, so the modules of one start share
    one reading; the core lets go of it once they are loaded (cache_clear)."""
    return json.loads(
        Path(__file__).with_name("verbs.json").read_text(encoding="utf-8")
    )


def _core_steps() -> frozenset[str]:
    """the verbs the catalog (verbs.json, the kit's) marks core_role "step": the core runs them itself, nobody types them. The Go
    service (schema.VerbRole) reads the same catalog, so the two cannot disagree on who may run `_runtime`."""
    try:
        verbs = catalog()["operations"]
    except (OSError, ValueError, KeyError) as error:
        raise SystemExit(
            f"frostline: the kit has no readable verb catalog (verbs.json): {error}"
        ) from error
    return frozenset(
        name
        for name, row in verbs.items()
        if " " not in name and row.get("core_role") == "step"
    )


CORE_STEPS = _core_steps()
