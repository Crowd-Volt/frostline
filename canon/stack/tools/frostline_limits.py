#!/usr/bin/python3 -IB
"""frostline limits: the limits that apply to you now, read from the core through the public CLI.

Every value comes from where it is enforced: on a team box the box's and the account's device slots and the account's memory
share from the arbiter (`slot.status`: the numbers of /etc/frostline/team.json its `spawn supervise` refuses past), the administrator's
own count from `status` (`config.resources.max_devices`), and the count that the memory carries and the account's call share from
`device list` (`limits`, as the core holds devices and calls to them). Nothing is recomputed
here, so this view cannot drift from what the core does. Every other limit is a constant documented in the Limits table of
ALPHA-KNOWN-ISSUES.md.
"""

import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

# The kit installs this as libexec/frostline/frostline-limits and runs it from an open descriptor (/proc/self/fd/N): the modules it
# shares with `frostline usage` are in the kit's stack/tools, two folders up from the resolved file (beside it in the source tree).
_HERE = Path(os.path.realpath(__file__))
sys.path += [str(_HERE.parent), str(_HERE.parents[2] / "stack" / "tools")]
from frostline_memshare import pressure_lines, slot_status, team_share  # noqa: E402

CLI_TIMEOUT_S = 60
OTHER = "every other limit, and how to raise it: the Limits table in ALPHA-KNOWN-ISSUES.md (the kit's docs folder)"
DEVICE_SOURCES = {"FROSTLINE_MAX_DEVICES": "FROSTLINE_MAX_DEVICES"}
DEVICES_RAISE = "an administrator raises or removes FROSTLINE_MAX_DEVICES=N on the core's unit (systemctl --user edit frostline-core)"
TEAM_FILE = "/etc/frostline/team.json"
BOX_SLOTS_RAISE = "an administrator: sudo frostline team box --slots N"
MEMBER_SLOTS_RAISE = "an administrator: sudo frostline team set NAME --slots N"
DEVICES_FILE = "/etc/frostline/pool/devices"
DEVICES_OPEN = (
    "an administrator lets the memory alone refuse (when many apps grow at once, some devices then end and the machine can stand still"
    " for seconds): echo memory | sudo tee /etc/frostline/pool/devices"
)
DEVICES_CLOSE = "no further, one core keeps no more; an administrator goes back to the count that the memory carries: sudo rm /etc/frostline/pool/devices"
CALLS_RAISE = (
    "each device you have up adds calls, up to a fixed ceiling; or send fewer at once"
)


MEMORY_RAISE = (
    "an administrator gives this account more of the box: sudo frostline team remove NAME (or team set NAME --slots 0) for a"
    " member that runs no devices, or team set YOURS --slots N"
)
# The device count of the share is the one `up` refuses past, worked out for light apps (frostline_arbiter.SHARE_DEVICE_GIB).
MEMORY_NOTE = (
    "an upper bound for light apps; a large app with live content can need about 4.5 GiB a device;",
    "past it a device runs on memory other members leave idle (`up` says so); when they need it back the kernel reclaims yours first",
    "and, since anonymous memory cannot be reclaimed without swap, ends one of your apps (a borrower's apps are ranked first);",
    "check: frostline usage --since 24h --by app (mem peak); the pressure line below is your own slice's, sampled once a minute while",
    "devices are up: held at memory.high and stalled (the WARNING) means run fewer devices or raise the share",
)


class Failed(Exception):
    pass


def cli(executable: str, *argv: str) -> dict[str, Any]:
    """one public CLI read with --json: its object, or Failed with what it said"""
    try:
        done = subprocess.run(
            [executable, "--json", *argv],
            capture_output=True,
            text=True,
            timeout=CLI_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Failed(f"frostline {shlex.join(argv)} did not answer: {exc}") from exc
    try:
        doc = json.loads(done.stdout)
    except ValueError:
        raise Failed(
            f"frostline {shlex.join(argv)} answered no JSON: {done.stderr.strip()[-300:]}"
        ) from None
    if not isinstance(doc, dict) or doc.get("ok") is False:
        message = (
            doc.get("message") or doc.get("error") if isinstance(doc, dict) else None
        )
        raise Failed(
            f"frostline {shlex.join(argv)} failed: {message or done.stderr.strip()[-300:]}"
        )
    return doc


def team_slots(reply: dict[str, Any] | None) -> dict[str, int] | None:
    """the device slots of a member of a team box from `slot.status`: the box's (`box_slots`, `box_held`) and the account's
    (`slots`, `held`), as team.json sets them and the arbiter counts them; None on a personal box and for no member"""
    wanted = ("slots", "held", "box_slots", "box_held")
    if reply is None or not all(type(reply.get(k)) is int for k in wanted):
        return None
    return {k: reply[k] for k in wanted}


def limits(executable: str) -> list[dict[str, Any]]:
    """the limits rows: [{name, scope, value, used, source, raise}] (memory also: pressure, the arbiter's report of the slice)"""
    status, devices = cli(executable, "status"), cli(executable, "device", "list")
    rows = []
    reply = slot_status()
    slots = team_slots(reply)
    if (
        slots is not None
    ):  # a team box: the caps the arbiter refuses a launch past (ARBITER.md, Slots)
        rows.append(
            {
                "name": "devices",
                "scope": "box",
                "value": slots["box_slots"],
                "used": slots["box_held"],
                "source": f"box_slots in {TEAM_FILE}",
                "raise": BOX_SLOTS_RAISE,
            }
        )
        rows.append(
            {
                "name": "devices",
                "scope": "account",
                "value": slots["slots"],
                "used": slots["held"],
                "source": f"your slots in {TEAM_FILE}",
                "raise": MEMBER_SLOTS_RAISE,
            }
        )
    resources = (status.get("config") or {}).get("resources") or {}
    if isinstance(resources.get("max_devices"), int):
        source = resources.get("max_from")
        rows.append(
            {
                "name": "devices",
                # a personal box's one core is the box's cap; on a team box each member's core has its own, under the slots above
                "scope": "box" if slots is None else "core",
                "value": resources["max_devices"],
                "used": devices.get("live"),
                "source": DEVICE_SOURCES.get(source, source),
                "raise": DEVICES_RAISE,
            }
        )
    share = team_share(reply)
    if share is not None:
        members = share["members"]
        rows.append(
            {
                "name": "memory",
                "scope": "account",
                "value": round(share["memory_share"] / (1 << 30), 1),
                "cap": round(
                    share.get("memory_ceiling", share["memory_cap"]) / (1 << 30), 1
                ),
                "fits": share["memory_devices"],
                "note": " ".join(MEMORY_NOTE),
                "used": share["held"],
                "source": f"{share['slots']} of {share['total_slots']} device slots among {members} member{'' if members == 1 else 's'}"
                f" of the box's {share['box_memory'] / (1 << 30):.1f} GiB",
                "raise": MEMORY_RAISE,
                "pressure": share.get("pressure"),
                "lending_off": share.get("lending_off"),
            }
        )
    for limit in devices.get("limits") or []:
        if isinstance(limit, dict) and limit.get("name") == "devices":
            opened, ignored = limit.get("opened") is True, limit.get("ignored")
            rows.append(
                {
                    "name": "devices",
                    "scope": limit.get("scope"),
                    "value": limit.get("value"),
                    "used": limit.get("used"),
                    "source": f"opened in {DEVICES_FILE}: the memory refuses first"
                    if opened
                    else "what the box's memory carries"
                    + (f"; the setting does not count: {ignored}" if ignored else ""),
                    "raise": DEVICES_CLOSE if opened else DEVICES_OPEN,
                }
            )
        if isinstance(limit, dict) and limit.get("name") == "calls":
            rows.append(
                {
                    "name": "calls",
                    "scope": limit.get("scope"),
                    "value": limit.get("value"),
                    "used": limit.get("used"),
                    "source": "your devices up",
                    "raise": CALLS_RAISE,
                }
            )
    return rows


DEVICE_WHERE = {
    "box": "on this box",
    "account": "for your account",
    "core": "for your core",
}


def lines(rows: list[dict[str, Any]]) -> list[str]:
    said = {
        "devices": lambda r: (
            f"{r['value']} devices {DEVICE_WHERE.get(r['scope'], 'on this box')} ({r['source']})"
        ),
        "memory": lambda r: (
            f"{r['value']} GiB share for your account, at most {r['fits']} device{'' if r['fits'] == 1 else 's'} in it ({r['source']});"
            f" your ceiling now {r['cap']} GiB: past the share you borrow what other members leave idle"
        ),
        "calls": lambda r: (
            f"{r['value']} calls at once for your account ({r['source']})"
        ),
    }
    used = {
        "devices": "{} up",
        "memory": "{} up",
        "calls": "{} open",
    }
    out = []
    for r in rows:
        out.append(
            f"{r['name']:<8} {said[r['name']](r):<46} {used[r['name']].format(r['used'])}"
        )
        if r["name"] == "memory":
            out.extend(
                f"{'':<8} {'note: ' if i == 0 else '      '}{line}"
                for i, line in enumerate(MEMORY_NOTE)
            )
            out.extend(f"{'':<8} {line}" for line in pressure_lines(r.get("pressure")))
            if r.get(
                "lending_off"
            ):  # the box does not bound what an account can strand in shared memory (ARBITER.md)
                out.append(
                    f"{'':<8} lending: off ({r['lending_off']}): your ceiling is your share; an administrator runs install.sh --team again"
                )
        out.append(f"{'':<8} raise: {r['raise']}")
    if not rows:
        out.append(
            "this core reports no limits (it predates them): see the Limits table in ALPHA-KNOWN-ISSUES.md"
        )
    else:
        out.append(OTHER)
    return out


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="frostline limits",
        description="the limits that apply to you now, and how to raise them",
    )
    p.add_argument(
        "--json",
        action="store_true",
        help="one JSON object: {ok, limits: [{name, scope, value, used, source, raise}]} (the memory row also: pressure, your slice's report)",
    )
    return p


def main() -> int:
    args = parser().parse_args()
    as_json = args.json or os.environ.get("FROSTLINE_JSON") == "1"
    executable = os.environ.get("FROSTLINE_BIN", "")
    if not Path(executable).is_absolute() or not os.access(executable, os.X_OK):
        parser().error(
            "FROSTLINE_BIN must be an absolute path to the public frostline executable"
        )
    try:
        rows = limits(executable)
    except Failed as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": "failed", "message": str(exc)}))
        else:
            print(f"frostline limits: {exc}", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps({"ok": True, "limits": rows, "other": OTHER}))
    else:
        print("\n".join(lines(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
