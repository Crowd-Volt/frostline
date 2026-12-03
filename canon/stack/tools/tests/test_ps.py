"""tooling lane (TOOLING-GAP-AUDIT row 7): `frostline device list` and `frostline down --all --wait`.
Run: python3 -m unittest canon/stack/tools/tests/test_ps.py"""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-ps-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True

P1, P2, P3 = (
    "/var/lib/frostline/dn-aaaaaa11/p",
    "/var/lib/frostline/dn-bbbbbb22/p",
    "/var/lib/frostline/dn-cccccc33/p",
)


def sess(device, owner, prefix, **k):
    return dict(
        {
            "device": device,
            "owner": owner,
            "session": "agent-" + (device or "solo"),
            "app": "Hello.app",
            "state": "ready",
            "prefix": prefix,
            "t_up": 1000.0,
            "bound_end": 1600.0,
            "supervisor_pid": 11,
            "internal": False,
        },
        **k,
    )


from frostline_commands import lifecycle  # noqa: E402
from frostline_commands.host import Host  # noqa: E402


def left_rows(scans: list[dict] | None) -> list[dict]:
    """what the core's ps reports as leftover for these processes: one row per prefix"""
    by = {}
    for p in scans or []:
        by.setdefault(p.get("prefix"), []).append(p["pid"])
    return [{"prefix": k, "pids": sorted(v), "count": len(v)} for k, v in by.items()]


class WaitGone(unittest.TestCase):
    def host(self, t: list[float]) -> Host:
        return cast(
            "Host",
            SimpleNamespace(
                time=SimpleNamespace(
                    time=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s)
                )
            ),
        )

    def test_wait_gone(self):
        t = [0.0]
        seq = iter(
            [
                [{"pid": 1, "prefix": P1}],
                [{"pid": 1, "prefix": P1}],
                [{"pid": 9, "prefix": P3}],
            ]
            + [[]] * 50
        )
        ok, waited, left, live = lifecycle._wait_gone(
            self.host(t), {P1}, lambda: next(seq), lambda: [], 10
        )
        self.assertEqual(
            (ok, waited, left, live), (True, 0.5, [], [])
        )  # another prefix's process does not count
        t[0] = 0.0
        ok, waited, left, live = lifecycle._wait_gone(
            self.host(t), {P1}, lambda: [{"pid": 1, "prefix": P1}], lambda: ["d1"], 2
        )
        self.assertEqual((ok, left, live), (False, [{"pid": 1, "prefix": P1}], ["d1"]))


if __name__ == "__main__":
    unittest.main()
