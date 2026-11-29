"""tooling lane (TOOLING-GAP-AUDIT row 7): `frostline ps` and `frostline down --all --wait`.
Run: python3 -m unittest canon/stack/tools/tests/test_ps.py"""

import grp
import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-ps-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402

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

    def test_leftover_next(self):
        self.assertIn("kill 7 8", lifecycle._leftover_next([7, 8]))


class Cli(unittest.TestCase):
    def run_down_all(
        self,
        sessions,
        member=None,
        scans=None,
        downs=None,
        argv=("down", "--all", "--wait", "--timeout", "3"),
    ):
        a = F.parser().parse_args(list(argv))
        calls = []
        state = {"live": list(sessions)}

        def fake_run(cmd, **k):
            calls.append(cmd)
            dev = cmd[cmd.index("--device") + 1] if "--device" in cmd else None
            state["live"] = [s for s in state["live"] if s["device"] != dev]
            res = (downs or {}).get(
                dev, {"ok": True, "down_s": 1.5, "leftover": [], "reaped": []}
            )
            return mock.Mock(stdout=json.dumps(res) + "\n", stderr="", returncode=0)

        ps = [
            mock.patch(
                "frostline_sessions.live",
                lambda include_internal=True: [
                    s for s in state["live"] if include_internal or not s["internal"]
                ],
            ),
            mock.patch(
                "frostline_sessions.ps",
                lambda: {
                    "devices": state["live"],
                    "leftover": [
                        x
                        for x in left_rows(scans)
                        if x["prefix"] not in {s["prefix"] for s in state["live"]}
                    ],
                },
            ),
            mock.patch.object(F.subprocess, "run", fake_run),
            mock.patch.object(F, "MULTI", bool(member)),
            mock.patch.object(F, "GATED", False),
            mock.patch.object(F, "CALLER", member),
            mock.patch.object(F.USERS, "is_admin", lambda u: False),
            mock.patch("frostline_sessions.scan", lambda: list(scans or [])),
        ]
        for p in ps:
            p.start()
        try:
            return F.cmd_down(a), calls
        finally:
            for p in ps:
                p.stop()

    def test_stops_every_device_and_verifies(self):
        out, calls = self.run_down_all(
            [
                sess("d1", None, P1),
                sess("d2", None, P2),
                sess("bgcache", None, P3, internal=True),
            ]
        )
        self.assertEqual(
            [c[c.index("--device") + 1] for c in calls], ["d1", "d2"]
        )  # never the runtime's device
        self.assertEqual(
            (
                out["ok"],
                out["count"],
                out["cleanup_verified"],
                out["left_processes"],
                out["still_live"],
            ),
            (True, 2, True, [], []),
        )
        self.assertEqual(
            out["stopped"][0],
            {
                "device": "d1",
                "session": "agent-d1",
                "app": "Hello.app",
                "ok": True,
                "down_s": 1.5,
                "leftover": [],
                "reaped": [],
            },
        )

    def test_member_stops_only_own_devices_and_is_told_nothing_of_the_rest(self):
        """The child that runs `down --all` is the service user, so the core answers its `ps` with every device and every
        leftover on the box. The caller here is a real team member (the identity functions run on a group table, not a
        stub), and the core's answer is the service user's view, as production gives it."""
        U = F.USERS

        def group(name: str) -> grp.struct_group | None:
            if name == U.USERS_GROUP:
                return grp.struct_group(("frostline-users", "x", 4000, ["flalice", "flbob"]))
            if name == U.ADMIN_GROUP:
                return grp.struct_group(("frostline-admin", "x", 4001, ["flcarol"]))
            return None

        service_view = {
            "devices": [sess("al", "flalice", P1), sess("bob", "flbob", P2)],
            "leftover": [{"prefix": P3, "pids": [77], "count": 1, "names": {"BobSecretApp": 1}, "oldest_s": 5.0}],
        }
        live = list(service_view["devices"])
        calls = []

        def fake_run(cmd: list[str], **k: object) -> mock.Mock:
            calls.append(cmd)
            live[:] = [s for s in live if s["device"] != cmd[cmd.index("--device") + 1]]
            return mock.Mock(stdout=json.dumps({"ok": True, "down_s": 1.0}) + "\n", stderr="", returncode=0)

        with (
            mock.patch.object(U, "_group", group),
            mock.patch.object(U, "core_call", lambda *a, **k: {**service_view, "devices": list(live)}),
            mock.patch.object(F.subprocess, "run", fake_run),
        ):
            caller = U.caller(env={"SUDO_USER": "flalice"}, euid=os.geteuid() or 1)
            self.assertEqual(caller, "flalice")
            self.assertFalse(U.is_admin(caller))
            with (
                mock.patch.object(F, "CALLER", caller),
                mock.patch.object(F, "MULTI", caller is not None and U.multi_user()),
                mock.patch.object(F, "GATED", False),
            ):
                out = F.cmd_down(F.parser().parse_args(["down", "--all", "--wait", "--timeout", "3"]))
        self.assertEqual([c[c.index("--device") + 1] for c in calls], ["al"])
        self.assertNotIn("not_yours", out)  # bob's device is not named
        self.assertEqual(out["other_leftover"], [])  # nor his dead device's processes
        self.assertEqual((out["ok"], out["count"], out["still_live"]), (True, 1, []))

    def test_without_a_team_the_other_leftover_is_the_whole_box(self):
        out, _ = self.run_down_all(
            [sess("d1", None, P1)], scans=[{"pid": 9, "comm": "mldr", "prefix": P2, "age_s": 3.0}]
        )
        self.assertEqual([r["prefix"] for r in out["other_leftover"]], [P2])

    def test_leftover_is_an_error_with_pids(self):
        with self.assertRaises(F.Fail) as c:
            self.run_down_all(
                [sess("d1", None, P1)],
                scans=[{"pid": 4242, "comm": "mldr", "prefix": P1, "age_s": 40.0}],
            )
        e = c.exception
        self.assertEqual(e.kind, "cleanup-failed")
        self.assertIn("1 process(es) are left after", e.message)
        self.assertEqual(
            e.extra["left_processes"],
            [{"pid": 4242, "comm": "mldr", "prefix": P1, "age_s": 40.0}],
        )
        from frostline_run import teardown_reply

        remaining = {"kind": "runtime-processes", "count": 1}
        single = lifecycle._teardown_result({"ok": False, "leftover": [4242]})
        self.assertEqual(e.extra["remaining_resources"], [remaining])
        self.assertEqual(single["remaining_resources"], [remaining])
        self.assertEqual(teardown_reply(e.extra), teardown_reply(single))
        self.assertIn("kill 4242", e.extra["next"])
        self.assertFalse(e.extra["cleanup_verified"])

    def test_nothing_up(self):
        out, calls = self.run_down_all([])
        self.assertEqual(
            (out["ok"], out["count"], calls, out["note"]),
            (True, 0, [], "nothing of yours was up"),
        )


if __name__ == "__main__":
    unittest.main()
