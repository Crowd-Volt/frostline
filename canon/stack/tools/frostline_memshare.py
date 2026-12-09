"""frostline_memshare: an account's memory share and its slice's pressure on a team box, from the arbiter's `slot.status`, for the
`frostline limits` and `frostline usage` extensions (one module in the kit's stack/tools: a file is packed in one place only)."""

import os
import sys
from pathlib import Path
from typing import Any


def slot_status() -> dict[str, Any] | None:
    """the arbiter's `slot.status` for this account, which `up` asks too (it enforces the same numbers at the slot it gives); None
    where there is no arbiter to ask"""
    sys.path.append(
        str(Path(os.path.realpath(__file__)).parent)
    )  # the wire module is beside this one, in the kit and the tree
    try:
        import frostline_nsproto as proto
    except ImportError:
        return None

    try:
        reply = proto.call("slot.status", timeout=3)
    except (OSError, EOFError, ValueError, proto.ProtocolError):
        return None
    return reply if isinstance(reply, dict) and reply.get("ok") else None


def team_share(reply: dict[str, Any] | None) -> dict[str, Any] | None:
    """the memory share of a member of a team box from `slot.status`; None on a personal box, for no member, and where there is no
    arbiter to ask"""
    if reply is None:
        return None
    wanted = (
        "memory_share",
        "memory_cap",
        "memory_devices",
        "members",
        "total_slots",
        "box_memory",
        "slots",
        "held",
    )
    return reply if all(type(reply.get(k)) is int for k in wanted) else None


def pressure_lines(p: object) -> list[str]:
    """what the account's own slice says about its devices (the arbiter's `pressure`): the numbers always, the warning when there is one"""
    if not isinstance(p, dict):
        return []
    if not p.get("psi"):
        return ["pressure: not reported (this kernel has no PSI: boot with psi=1)"]

    def pct(v: object) -> str:
        return f"{v:.0f}%" if isinstance(v, (int, float)) else "?"

    def gib(v: object) -> str:
        return f"{v / (1 << 30):.1f} GiB" if isinstance(v, int) else "no limit"

    out = [
        f"pressure: memory {pct(p.get('memory_some_avg60'))}, disk reads {pct(p.get('io_some_avg60'))} of the last minute stalled"
        f" (hour peak {pct(p.get('peak_avg60_1h'))}); {gib(p.get('memory_current'))} held of {gib(p.get('memory_high'))}"
        f" before reclaim starts; at that limit {p.get('high_events_5m', 0)} time(s) in 5 minutes"
    ]
    if p.get("warn"):
        out.append(f"WARNING: {p['warn']}")
    return out
