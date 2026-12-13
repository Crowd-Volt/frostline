"""d.all(devices): one call on many devices at once (DESIGN-multidev 2a, 2c).

The guest is node running the real prelude against a real Broker (see codemode_bridge.py); the fake client answers by verb and
records the device each call named, so a group's fan-out, its per-member failures and its run locks are checked end to end.
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import codemode_bridge as bridge  # noqa: E402
import frostline_run as RUN  # noqa: E402


class Devices:
    """a fake frostline client for several devices: REPLIES maps (device, verb) or verb to a reply; every call is recorded as
    (device, verb), and DELAY seconds are spent in each call so overlap can be measured"""

    def __init__(
        self, replies: dict[Any, dict[str, Any]] | None = None, delay: float = 0.0
    ) -> None:
        self.replies = replies or {}
        self.delay = delay
        self.calls: list[tuple[str, str]] = []
        self.probes: list[
            str
        ] = []  # the broker's custody checks of a member before its lock (REVIEW-2023 M1)
        self.in_flight = 0
        self.most_in_flight = 0
        self._lock = threading.Lock()

    def __call__(self, argv: list[str], run_id: str, **kw: object) -> dict[str, Any]:
        device, verb = argv[2], argv[3]
        if kw.get("max_seconds") == RUN.CUSTODY_PROBE_S:
            with self._lock:
                self.probes.append(device)
            return dict(
                self.replies.get((device, "custody"), {"ok": True, "cmd": "status"})
            )
        with self._lock:
            self.calls.append((device, verb))
            self.in_flight += 1
            self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            time.sleep(self.delay)
            reply = self.replies.get(
                (device, verb), self.replies.get(verb, {"ok": True, "cmd": verb})
            )
            return dict(reply)
        finally:
            with self._lock:
                self.in_flight -= 1


TREE = {
    "ok": True,
    "cmd": "ui-tree",
    "nodes": [
        {
            "i": 0,
            "p": -1,
            "cls": "UIButton",
            "label": "Go",
            "vis": True,
            "button": True,
            "c": [100, 40],
        }
    ],
    "truncated": False,
    "screen": [390, 844],
}


@unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
class Groups(unittest.TestCase):
    def setUp(self) -> None:
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        patch = mock.patch.dict(
            os.environ, {"XDG_STATE_HOME": state.name, "FROSTLINE_SESSION": "sessa"}
        )
        patch.start()
        self.addCleanup(patch.stop)

    def run_script(self, script: str, devices: Devices) -> tuple[Any, "RUN.Broker"]:
        code, out, broker = bridge.run_guest(script, devices)
        broker.teardown()
        self.assertEqual(code, 0, out)
        return json.loads(out), broker

    def test_a_group_runs_the_call_on_every_member_in_its_order(self) -> None:
        devices = Devices({"look": TREE})
        out, broker = self.run_script(
            'const g = d.all([d, d.on("b"), "c"]); const r = g.tap({x: 1, y: 2});\n'
            "return {ok: r.ok, failed: r.failed, order: r.devices.map(x => x.device), each: r.devices.map(x => x.ok),\n"
            "members: g.members.length, timed: typeof r.call_ms}",
            devices,
        )
        self.assertEqual(
            out,
            {
                "ok": True,
                "failed": [],
                "order": ["d1", "b", "c"],
                "each": [True] * 3,
                "members": 3,
                "timed": "number",
            },
        )
        self.assertEqual(
            sorted(devices.calls), [("b", "tap"), ("c", "tap"), ("d1", "tap")]
        )
        self.assertEqual(broker.calls, 4)  # the envelope and one call per member
        self.assertIsNone(broker.first_failure)

    def test_members_run_at_once_and_at_most_group_parallel_of_them(self) -> None:
        devices = Devices(delay=0.3)
        started = time.monotonic()
        out, _ = self.run_script(
            'return d.all(["a1", "a2", "a3", "a4", "a5", "a6", "a7", "a8"]).tap({x: 1, y: 2}).failed',
            devices,
        )
        wall = time.monotonic() - started
        self.assertEqual(out, [])
        self.assertEqual(devices.most_in_flight, RUN.GROUP_SLOTS)
        self.assertLess(wall, 8 * 0.3 * 0.6)  # two waves, not eight calls in a row

    def test_one_member_s_failure_is_its_slot_and_never_throws(self) -> None:
        miss = {
            "ok": False,
            "cmd": "tap",
            "error": "not-found",
            "message": "Go is not visible",
        }
        devices = Devices({("b", "tap"): miss})
        out, broker = self.run_script(
            'const r = d.all([d, "b"]).tap({x: 1, y: 2}); return [r.ok, r.failed, r.devices[1].error, r.devices[0].ok]',
            devices,
        )
        self.assertEqual(out, [False, ["b"], "not-found", True])
        self.assertIsNone(broker.first_failure)

    def test_an_unverified_member_stops_alone_and_the_others_go_on(self) -> None:
        broken = {
            "ok": False,
            "cmd": "tap",
            "error": "device-failed",
            "message": "the device stopped answering",
        }
        devices = Devices({("b", "tap"): broken})
        out, broker = self.run_script(
            'const g = d.all([d, "b"]); g.tap({x: 1, y: 2}); const r = g.tap({x: 3, y: 4});\n'
            'let after = null; try { d.on("b").status() } catch (e) { after = e.code }\n'
            "d.tap({x: 5, y: 6}); return [r.failed, r.devices[1].error, r.devices[1].stopped, after]",
            devices,
        )
        self.assertEqual(out, [["b"], "run-stopped", True, "run-stopped"])
        self.assertIsNone(broker.first_failure)
        self.assertEqual(
            devices.calls.count(("b", "tap")), 1
        )  # nothing more was sent to the stopped member
        self.assertEqual(devices.calls.count(("d1", "tap")), 3)

    def test_the_run_s_own_device_keeps_the_run_s_rule_in_a_group(self) -> None:
        broken = {
            "ok": False,
            "cmd": "tap",
            "error": "device-failed",
            "message": "the device stopped answering",
        }
        devices = Devices({("d1", "tap"): broken})
        code, out, broker = bridge.run_guest(
            'd.all([d, "b"]).tap({x: 1, y: 2}); d.on("b").status(); return 1', devices
        )
        broker.teardown()
        self.assertNotEqual(code, 0, out)
        self.assertEqual((broker.first_failure or {}).get("error"), "device-failed")
        self.assertNotIn(("b", "status"), devices.calls)

    def test_a_custody_refusal_answers_in_its_slot_without_the_other_session(
        self,
    ) -> None:
        refused = {
            "ok": False,
            "cmd": "status",
            "error": "permission",
            "refused_by": "custody",
            "message": "device b belongs to another agent session",
        }
        devices = Devices({("b", "status"): refused})
        out, _ = self.run_script(
            'const r = d.all([d, "b"]).status(); return [r.failed, r.devices[1]]',
            devices,
        )
        self.assertEqual(out[0], ["b"])
        self.assertEqual(out[1]["error"], "permission")
        self.assertEqual(out[1]["refused_by"], "custody")
        self.assertEqual(out[1]["device"], "b")

    def test_a_member_another_run_drives_answers_busy_without_that_run(self) -> None:
        with mock.patch.dict(os.environ, {"FROSTLINE_SESSION": "sessb"}):
            theirs, busy = RUN.acquire_run_locks("b", 50, "r-theirs")
            self.assertIsNotNone(theirs, busy)
        self.addCleanup(theirs.release)
        devices = Devices()
        out, _ = self.run_script(
            'const r = d.all([d, "b"]).status(); return r.devices[1]', devices
        )
        self.assertEqual(out["error"], "busy")
        self.assertEqual(out["message"], "device b is busy: another run holds it")
        for told in (
            "r-theirs",
            "since",
            "elapsed_s",
            "running",
        ):  # REVIEW-2023 M1: nothing about when another run runs
            self.assertNotIn(told, json.dumps(out))
        self.assertNotIn(("b", "status"), devices.calls)

    def test_custody_answers_before_a_member_s_lock_is_taken(self) -> None:
        """REVIEW-2023 M1: a device of another session is refused before its run lock is touched, so it never holds up that
        session's runs; a member whose call the core refuses lets its lock go at once"""
        refused = {
            "ok": False,
            "error": "permission",
            "refused_by": "custody",
            "message": "device belongs to another agent session",
        }
        devices = Devices({("a-victim", "custody"): refused, ("b", "look"): refused})
        code, out, broker = bridge.run_guest(
            'const r = d.all([d, "a-victim", "b"]).look(); return r.devices.map(x => [x.device, x.error || null])',
            devices,
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            json.loads(out),
            [["d1", None], ["a-victim", "permission"], ["b", "permission"]],
        )
        self.assertNotIn(("a-victim", "look"), devices.calls)
        for name in ("a-victim", "b"):  # the run is still open: neither lock is held
            locks, busy = RUN.acquire_run_locks(name, 50, "r-victim")
            self.assertIsNotNone(locks, (name, busy))
            locks.release()
        broker.teardown()

    def test_every_group_of_the_account_shares_its_member_call_slots(self) -> None:
        """REVIEW-2023 M2: member calls in flight across all of the account's groups stay under GROUP_SLOTS, so two groups never
        take every core call the person's own commands need"""
        taken = [
            RUN._try_flock(RUN.state_dir() / f"group-slot-{k}.lock")
            for k in range(RUN.GROUP_SLOTS - 1)
        ]
        self.addCleanup(lambda: [os.close(fd) for fd in taken if fd is not None])
        self.assertNotIn(None, taken)
        devices = Devices(delay=0.05)
        out, _ = self.run_script(
            'return d.all([d, "b", "c", "e"]).status().ok', devices
        )
        self.assertTrue(out)
        self.assertEqual(devices.most_in_flight, 1)

    def test_a_member_s_lock_outlives_the_run_while_its_call_is_in_flight(self) -> None:
        """REVIEW-2023 M3: teardown lets go of an idle member's lock, and of a busy one's only when its call ends"""
        broker = RUN.Broker(Devices(), run_id="r-m3", device="d1", journal=False)
        self.assertIsNone(broker._lock_member("b"))
        self.assertIsNone(broker._lock_member("c"))
        broker._member_calls["b"] = 1
        broker.teardown()
        self.assertIsNone(RUN.acquire_run_locks("b", 50, "r-next")[0])
        free, _ = RUN.acquire_run_locks("c", 50, "r-next")
        self.assertIsNotNone(free)
        free.release()
        broker._member_calls["b"] = 0
        broker._unlock_member("b")
        free, _ = RUN.acquire_run_locks("b", 50, "r-next")
        self.assertIsNotNone(free)
        free.release()

    def test_a_member_s_budget_stop_ends_the_run(self) -> None:
        """REVIEW-2023 M4: a budget stop ends the run, whichever device it came from, as the run's words say"""
        devices = Devices(
            {("b", "status"): {"ok": True, "cmd": "status", "pad": "x" * 4096}}
        )
        with mock.patch.object(RUN, "MAX_CALL_REPLY_BYTES", 1024):
            code, out, broker = bridge.run_guest(
                'd.all([d, "b"]).status(); return d.status().ok', devices
            )
        broker.teardown()
        self.assertEqual((broker.first_failure or {}).get("error"), "budget", out)

    def test_a_group_holds_its_members_run_locks_to_the_end_of_the_run(self) -> None:
        devices = Devices()
        code, out, broker = bridge.run_guest(
            'd.all([d, "b"]).status(); return 1', devices
        )
        self.assertEqual(code, 0, out)
        locks, busy = RUN.acquire_run_locks("b", 50, "r-other")
        self.assertIsNone(locks)
        self.assertEqual(busy[0], "device")
        broker.teardown()
        locks, busy = RUN.acquire_run_locks("b", 50, "r-other")
        self.assertIsNotNone(locks, busy)
        locks.release()

    def test_a_pinned_token_s_group_touches_nothing_outside_its_pin(self) -> None:
        """SEC-2018c S2: as for d.on(NAME), the pin answers first. A name outside it is `scope` whatever it names (another
        session's device, one another run drives, none at all): no custody probe, no run lock, no group slot"""
        pin = {
            "scopes": ["drive", "read"],
            "devices": ["d1"],
            "name": "x",
            "id": "x",
            "hash": "0" * 64,
            "uid": os.getuid(),
        }
        with mock.patch.dict(os.environ, {"FROSTLINE_SESSION": "sessb"}):
            theirs, busy = RUN.acquire_run_locks("held", 50, "r-theirs")
            self.assertIsNotNone(theirs, busy)
        self.addCleanup(theirs.release)
        custody = {"ok": False, "cmd": "status", "error": "permission"}
        devices = Devices({("other", "custody"): custody})
        broker = RUN.Broker(
            devices, run_id="r-pin", device="d1", journal=False, token_policy=pin
        )
        with mock.patch.object(
            broker, "_group_slot", side_effect=broker._group_slot
        ) as slots:
            code, out, _ = bridge.run_guest(
                'const r = d.all([d, "other", "held", "made-up"]).status();\n'
                'const w = d.all(["other"]).wait({ms: 1});\n'
                "return [r.devices.map(x => [x.device, x.ok, x.error]), w.devices[0].error]",
                devices,
                broker=broker,
            )
        locks = {path.name for path in RUN.state_dir().glob("run-dev-*.lock")}
        broker.teardown()
        self.assertEqual(code, 0, out)
        self.assertEqual(
            json.loads(out),
            [
                [
                    ["d1", True, None],
                    ["other", False, "scope"],
                    ["held", False, "scope"],
                    ["made-up", False, "scope"],
                ],
                "scope",
            ],
        )
        self.assertEqual((devices.probes, devices.calls), ([], [("d1", "status")]))
        self.assertEqual(slots.call_count, 1)  # the run's own device alone
        self.assertEqual(locks, {RUN.device_key("held").join(("run-dev-", ".lock"))})
        self.assertEqual(
            broker.calls, 7
        )  # two groups and five members, as any run is charged

    def test_a_refused_shape_throws_before_any_member_is_called(self) -> None:
        devices = Devices()
        out, broker = self.run_script(
            "const seen = [];\n"
            'for (const f of [() => d.all([d, "b"]).tap({x: 1, y: 2}, {bogus: 1}), () => d.all("b"), () => d.all([d, d]),\n'
            '                  () => d.all([d, "b"]).watch({}), () => d.all([d]).frame.nope(), () => d.all([d]).wait(() => 1)]) {\n'
            "  try { f(); seen.push(null) } catch (e) { seen.push([e.name, e.code]) } }\n"
            "return seen",
            devices,
        )
        self.assertEqual(out, [["TypeError", "usage"]] * 6)
        self.assertEqual(devices.calls, [])
        self.assertIsNone(broker.first_failure)

    def test_all_with_no_devices_is_every_device_of_this_session_that_is_up(
        self,
    ) -> None:
        listed = {
            "ok": True,
            "cmd": "device",
            "devices": [
                {"device": "d1", "state": "ready"},
                {"device": "b", "state": "ready"},
                {"device": "gone", "state": "ended"},
                # a down of a device boots a warm-pool refill under its name: no device of the session up, in any state
                {"device": "c", "state": "booting", "standby": True},
                {"device": "e", "state": "standby", "standby": True},
            ],
        }
        devices = Devices({"device": listed})
        out, _ = self.run_script(
            "return d.all().status().devices.map(x => x.device)", devices
        )
        self.assertEqual(out, ["d1", "b"])
        self.assertEqual(
            sorted(c for c in devices.calls if c[1] == "status"),
            [("b", "status"), ("d1", "status")],
        )


if __name__ == "__main__":
    unittest.main()
