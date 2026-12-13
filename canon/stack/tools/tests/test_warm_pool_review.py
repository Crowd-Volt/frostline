"""lab 3 v198: regression tests for the twelve findings of REVIEW-1266 (the warm pool manager's one review). Each class names its
finding; each test failed on 281d5a627 (before the fixes) and passes after. The fake host is test_warm_pool_auto's Box."""

from __future__ import annotations

import fcntl
import json
import os
import sys
import threading
import time
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import test_warm_pool_auto as T  # noqa: E402

Record = dict[str, Any]

T.NAMES.update(
    {
        "capacity_check",
        "own_live_devices",
        "_session_dir",
        "cmd_supervise",
        "_standby_expire",
        "_claim_ui_deadline",
        "_visible_holders",
        "_device_trust_roots",
        "_warm_trust_digest",
        "_pool_request_live",
        "_pool_withdraw",
        "_pool_cgroup_headroom_gb",
        "warm_pool_file_read",
        "_pool_should_yield",
        "_pool_reclaim_path",
    }
)
T.CONSTS.update({"POOL_REQUEST_TTL_S", "WARM_POOL_IDLE_MAX_MIN", "WARM_POOL_FILE"})
Fail = T.Fail


def box_ns(
    test: unittest.TestCase, box: T.Box, _real_claim: bool = False, **over: object
) -> Record:
    if (
        "FROSTLINE_WARM_POOL" not in os.environ
    ):  # these reviews run with an admin's "1" (the default depends on the box)
        os.environ["FROSTLINE_WARM_POOL"] = "1"
        test.addCleanup(os.environ.pop, "FROSTLINE_WARM_POOL", None)
    base: Record = dict(
        _boot_id=lambda: "boot-1",
        APPS=box.root / "apps",
        R=box.root / "R",
        host_timezone=lambda: "Europe/Paris",
        _capacity_why=lambda b, held: None,
        _me=lambda: over.get("CALLER"),
        _next_down=lambda h: "down",
        GATED=False,
        _DEV_GIVEN=False,
        SOLO=False,
        USERS=SimpleNamespace(read_owner=lambda d: None, is_admin=lambda c: False),
        H=SimpleNamespace(launch_settings=lambda app: {}),
        DEVICE_RAM_GB=1.5,
        RAM_RESERVE_GB=1.0,
    )
    base.update(over)
    if _real_claim:  # the real _up_warm (other tests use the fake claim)
        T.NAMES.add("_up_warm")
    try:
        ns = box.ns(**base)
    finally:
        T.NAMES.discard("_up_warm")
    for k, v in over.items():  # a fake for a lifted function wins over its definition
        if v is not None and k in T.NAMES:
            ns[k] = v
    if "POOL_LOCK_WAIT_S" not in over:
        ns["POOL_LOCK_WAIT_S"] = 0.3
    return ns


def pool_standby(
    box: T.Box,
    device: str,
    sid: str,
    t_up: float,
    owner: str | None = None,
    pool: bool = True,
    state: str = "standby",
) -> None:
    sb: Record = {"idle_s": 600, "owner": owner}
    if pool:
        sb["pool"] = {"token": "t-" + sid}
    box.put({"id": sid, "state": state, "t_up": t_up, "standby": sb}, device=device)


class P1CapacityCrossMember(unittest.TestCase):
    """root's bar: member B cannot claim, evict, observe or be charged for member A's standby. A full box asks the host's pool
    standbys to yield; each one's own supervisor ends it. B's launch writes nothing into another device's state."""

    def test_a_full_box_launch_writes_into_no_other_device(self) -> None:
        box = T.Box(self, device="a-1")
        ns = box_ns(self, box, MULTI=True, CALLER="bob", _standby_stop=None)
        pool_standby(box, "a-2", "alice-manual", 10, owner="alice", pool=False)
        pool_standby(box, "a-3", "alice-pool", 20, owner="alice")
        ns["_capacity_why"] = lambda b, held: "full"
        t0 = time.time()
        ns["time"] = SimpleNamespace(
            time=lambda: (
                t0 + 25
                if len(ns.setdefault("_calls", [])) > 2 or ns["_calls"].append(1)
                else t0
            ),
            sleep=lambda s: None,
            monotonic=time.monotonic,
        )
        ns["_pool_evict_for_capacity"]("full")
        for d in ("a-2", "a-3"):
            self.assertEqual(
                sorted(x.name for x in (box.agent / "devices" / d).glob("stop-*")),
                [],
                d,
            )
        self.assertTrue((box.agent / "devices" / "pool-reclaim.json").exists())

    def test_only_the_oldest_free_pool_standby_yields(self) -> None:
        box = T.Box(self, device="a-9")
        pool_standby(box, "a-2", "manual", 1, pool=False)
        pool_standby(box, "a-3", "old", 10)
        pool_standby(box, "a-4", "new", 20)
        (box.agent / "devices" / "pool-reclaim.json").write_text(
            json.dumps({"t": time.time(), "device": "a-1"})
        )
        got = {}
        for d in ("a-2", "a-3", "a-4"):
            ns = box_ns(self, box, DEVICE=d, STATE=box.agent / "devices" / d)
            got[d] = ns["_pool_should_yield"](box.read(d))
        self.assertEqual(got, {"a-2": False, "a-3": True, "a-4": False})
        (box.agent / "devices" / "pool-reclaim.json").write_text(
            json.dumps({"t": time.time() - 60, "device": "a-1"})
        )
        ns = box_ns(self, box, DEVICE="a-3", STATE=box.agent / "devices" / "a-3")
        self.assertFalse(ns["_pool_should_yield"](box.read("a-3")), "a stale request")

    def test_a_team_box_arbiter_refusal_evicts_the_members_free_standby(self) -> None:
        """root 12-13: on a team box the core's own checks pass (the arbiter decides), but the arbiter's member slots and memory share
        count the member's free pool standby: a real up asks it to yield first, and waits while the arbiter still refuses"""
        box = T.Box(self, device="a-1")
        ns = box_ns(self, box, device_budget=lambda: {"max_devices": 8})
        ns["_holders"] = lambda: [{"device": "a-2", "pool": True}]
        asked = []
        ns["_pool_evict_for_capacity"] = lambda why: asked.append(why) or 1
        ns["_arbiter_status"] = lambda: {
            "free": False,
            "why": "m already runs 2 devices, the limit",
        }
        ns["capacity_check"]()
        self.assertEqual(asked, ["m already runs 2 devices, the limit"])
        asked.clear()
        ns["_arbiter_status"] = lambda: {"free": True}
        ns["capacity_check"]()
        self.assertEqual(asked, [])
        pool_standby(box, "a-2", "p-team", 10)
        ns = box_ns(self, box)
        seen = []

        def arbiter() -> Record:
            seen.append(1)
            if len(seen) >= 3:
                box.alive.discard(
                    "p-team"
                )  # its supervisor yielded and the arbiter's slot is free
                return {"free": True}
            return {"free": False}

        ns["_arbiter_status"] = arbiter
        self.assertEqual(ns["_pool_evict_for_capacity"]("the arbiter has no room"), 1)
        self.assertGreaterEqual(len(seen), 3)  # it waited while the arbiter refused

    def test_the_wait_ends_once_capacity_is_free(self) -> None:
        box = T.Box(self, device="a-1")
        ns = box_ns(self, box)
        pool_standby(box, "a-2", "p-old", 10)
        calls = []

        def cap(b: Record, held: list[Record]) -> str | None:
            calls.append(1)
            box.alive.discard("p-old")  # its supervisor yielded
            return None

        ns["_capacity_why"] = cap
        t0 = time.time()
        self.assertEqual(ns["_pool_evict_for_capacity"]("full"), 1)
        self.assertLess(time.time() - t0, 5)

    def test_a_refusal_names_no_foreign_device(self) -> None:  # also P3
        box = T.Box(self, device="a-1")
        ns = box_ns(
            self,
            box,
            MULTI=True,
            CALLER="bob",
            device_budget=lambda: {"max_devices": 1},
        )
        pool_standby(box, "a-2", "alice-pool", 20, owner="alice")
        ns["_holders"] = lambda: [
            {"device": "a-9", "owner": "carol", "app": "X"},
            {"device": "a-2", "owner": "alice", "pool": True},
        ]
        ns["_capacity_why"] = lambda b, held: "full"
        ns["_pool_evict_for_capacity"] = lambda why: 1
        with self.assertRaises(Fail) as cm:
            ns["capacity_check"]()
        text = json.dumps(cm.exception.extra, default=str)
        self.assertNotIn("a-2", text)


class SoloUpBesideAStandby(unittest.TestCase):
    """root 12-13 (#2830 turned the pool on): a plain solo `up` beside a free pool standby asks it to yield and boots, never busy;
    a claimed standby is a real device (busy names it); a standby that does not end in time is named, and nothing hangs"""

    def solo(self, box: T.Box, ends: bool) -> Record:
        ns = box_ns(
            self,
            box,
            DEVICE=None,
            _same_up_on_device=lambda: "frostline --device auto up",
        )
        ns["_holder"] = lambda p, x: {"device": p, "session": x["id"]}
        ns["_holder_text"] = lambda h: f"{h['session']} on {h['device']}"
        ns["_down_cmd"] = ns["_run_text"] = str
        t0 = ns["_t0"] = ns["_now"] = time.time()

        def sleep(_s: float) -> None:  # its supervisor ends it a few seconds after
            if ends and ns["_now"] - t0 >= 3:  # the request: the up waits for that
                box.alive.discard("p-1")
            ns["_now"] = ns["_now"] + 1

        ns["time"] = SimpleNamespace(
            time=lambda: ns["_now"], sleep=sleep, monotonic=time.monotonic
        )
        return ns

    def test_a_free_standby_yields_and_the_solo_up_proceeds(self) -> None:
        box = T.Box(self, device="a-1")
        pool_standby(box, "a-2", "p-1", 10)
        ns = self.solo(box, ends=True)
        ns["busy_if_devices"](evict=True)
        self.assertEqual(
            json.loads((box.agent / "devices" / "pool-reclaim.json").read_text())[
                "device"
            ],
            None,
        )
        ns["busy_if_devices"]()  # no busy

    def test_a_claimed_standby_is_a_real_device(self) -> None:
        box = T.Box(self, device="a-1")
        box.put(
            {
                "id": "p-1",
                "state": "ready",
                "t_up": 10,
                "standby": {"pool": {"token": "t"}, "claimed_at": 20.0},
            },
            device="a-2",
        )
        ns = self.solo(box, ends=True)
        ns["busy_if_devices"](evict=True)
        self.assertFalse((box.agent / "devices" / "pool-reclaim.json").exists())
        with self.assertRaises(Fail) as cm:
            ns["busy_if_devices"]()
        self.assertEqual(
            (cm.exception.kind, "p-1 on a-2" in str(cm.exception)), ("busy", True)
        )

    def test_a_standby_that_does_not_end_is_named_without_a_hang(self) -> None:
        box = T.Box(self, device="a-1")
        pool_standby(box, "a-2", "p-1", 10)
        ns = self.solo(box, ends=False)
        with self.assertRaises(Fail) as cm:
            ns["busy_if_devices"](evict=True)
        self.assertIn("p-1 on a-2", str(cm.exception))  # named, with its down
        self.assertIn("'device': 'a-2'", str(cm.exception))
        self.assertLessEqual(ns["_now"] - ns["_t0"], 25)  # bounded (fake clock)

    def test_a_claim_at_the_lock_wins_and_the_solo_up_is_busy(self) -> None:
        box = T.Box(self, device="a-1")
        pool_standby(box, "a-2", "p-1", 10)
        sup = box_ns(self, box, DEVICE="a-2", STATE=box.agent / "devices" / "a-2")
        (box.agent / "devices" / "a-2").mkdir()
        claim = os.open(
            box.agent / "devices" / "a-2" / "standby-claim.lock", os.O_RDWR | os.O_CREAT
        )
        self.addCleanup(os.close, claim)
        fcntl.flock(claim, fcntl.LOCK_EX)  # a claimant holds the claim lock
        got: list[object] = []
        ns = self.solo(box, ends=False)

        def update(**kw: object) -> None:
            box.put({**(box.read("a-2") or {}), **kw}, device="a-2")

        def sleep(_s: float) -> None:  # the standby's supervisor tries to yield
            rec = box.read("a-2") or {}
            if sup["_pool_should_yield"](rec):
                got.append(sup["_standby_expire"](rec, None, update))
            if len(got) == 2 and not rec["standby"].get("claimed_at"):
                sb = {**rec["standby"], "claimed_at": 30.0}
                update(state="ready", standby=sb)  # the claim commits
                fcntl.flock(claim, fcntl.LOCK_UN)
            ns["_now"] += 1

        ns["time"].sleep = sleep
        with self.assertRaises(Fail) as cm:
            ns["busy_if_devices"](evict=True)
        self.assertIn("p-1 on a-2", str(cm.exception))
        rec = box.read("a-2") or {}
        self.assertEqual(got[:2], [None, None])  # the yield waited on the claim
        self.assertEqual(
            (rec["state"], "expired_at" in rec["standby"]), ("ready", False)
        )
        self.assertLess(ns["_now"] - ns["_t0"], 10)  # busy at once, no 20 s wait

    def test_the_solo_up_asks_before_it_takes_the_host_lock(self) -> None:
        src = (HERE.parent / "frostline_commands" / "up_effects.py").read_text()
        self.assertLess(
            src.index("host.busy_if_devices(evict=True)"),
            src.index("os.open(host.LAUNCH_LOCK"),
        )


class AutoSlotBesideAStandby(unittest.TestCase):
    """root 12-13: every `--device auto` slot live, one a free pool standby: it gives its slot back (the pool's discard), the up
    takes it; a claimed standby is a real device: busy"""

    def auto(self, box: T.Box) -> tuple[Record, SimpleNamespace]:
        ns = box_ns(self, box, DEVICE=None)

        def set_device(name: str) -> None:
            ns["DEVICE"], ns["STATE"] = name, box.agent / "devices" / name

        def lock(name: str) -> int | None:  # a live supervisor holds its slot
            set_device(name)
            if (box.read(name) or {}).get("id") in box.alive:
                return None
            fd = os.open(os.devnull, os.O_RDONLY)
            self.addCleanup(os.close, fd)
            return fd

        ns.update(
            _auto_names=lambda: ["d1", "d2"],
            set_device=set_device,
            _lock_device=lock,
            read_session=lambda: box.read(ns["DEVICE"]),
            clear_dead_session=lambda s: None,
            _holder=lambda p, x: {"device": p},
        )
        return ns, SimpleNamespace(_locks=[])

    def test_a_free_standby_gives_its_slot_to_auto(self) -> None:
        box = T.Box(self, device="d1")
        box.put({"id": "real", "state": "ready", "t_up": 5}, device="d1")
        pool_standby(box, "d2", "p-1", 10)
        ns, a = self.auto(box)
        self.assertIsNotNone(ns["auto_slot"](a))
        self.assertEqual((ns["DEVICE"], [x[1] for x in box.stops]), ("d2", ["p-1"]))

    def test_a_claimed_standby_keeps_auto_busy(self) -> None:
        box = T.Box(self, device="d1")
        box.put({"id": "real", "state": "ready", "t_up": 5}, device="d1")
        sb = {"pool": {"token": "t"}, "claimed_at": 20.0}
        box.put({"id": "p-1", "state": "ready", "t_up": 10, "standby": sb}, device="d2")
        ns, a = self.auto(box)
        with self.assertRaises(Fail) as cm:
            ns["auto_slot"](a)
        self.assertEqual((cm.exception.kind, box.stops), ("busy", []))


class P1TrustAndTimeZone(unittest.TestCase):
    def setUp(self) -> None:
        self.box = T.Box(self)
        self.roots = self.box.root / "trust" / "roots"
        self.roots.mkdir(parents=True)
        self.tz = ["Europe/Paris"]
        self.ns = box_ns(
            self,
            self.box,
            _device_trust_roots=lambda: self.roots,
            host_timezone=lambda: self.tz[0],
        )
        self.s = self.box.standby(self.ns)

    def test_a_root_added_after_boot_falls_back(self) -> None:
        (self.roots / "new.der").write_bytes(b"r1")
        self.assertIn("trust", self.ns["_warm_mismatch"](T.up_args(), self.s) or "")

    def test_a_root_removed_after_boot_falls_back(self) -> None:
        (self.roots / "old.der").write_bytes(b"r0")
        s = self.box.standby(self.ns)
        (self.roots / "old.der").unlink()
        self.assertIn("trust", self.ns["_warm_mismatch"](T.up_args(), s) or "")

    def test_a_changed_host_time_zone_falls_back(self) -> None:
        self.tz[0] = "Asia/Kathmandu"
        self.assertIn("time zone", self.ns["_warm_mismatch"](T.up_args(), self.s) or "")

    def test_unchanged_matches(self) -> None:
        self.assertIsNone(self.ns["_warm_mismatch"](T.up_args(), self.s))


class P1DownFencing(unittest.TestCase):
    def test_a_second_down_fences_the_first_downs_refill(self) -> None:
        box = T.Box(self)
        ns = box_ns(self, box)
        box.put({"id": "s1", "state": "ready"})
        e1 = T.go_down_begin(ns, box.state)
        T.go_down_begin(ns, box.state)  # a second named down
        s = {
            "id": "s1",
            "app": {"source": str(box.app), "dir": str(box.root)},
            "ready_at": 1,
            "ui": True,
        }
        out = ns["_pool_request_refill"](s, {"ok": True}, e1)
        self.assertFalse((box.state / "pool-refill.json").exists())
        self.assertIn("skipped", out or {"skipped": 1})


class P1SupervisorKeepsAnAcceptedStop(unittest.TestCase):
    def test_a_stop_written_before_the_supervisor_ran_is_honoured(self) -> None:
        box = T.Box(self)
        box.put(
            {
                "id": "sb-1",
                "state": "booting",
                "run": str(box.root / "run"),
                "standby": {"pool": {}},
            }
        )
        (box.state / "stop-sb-1").write_text("1")
        updates = []
        ns = box_ns(self, box, supervisor_merge=lambda sid, s, kw: updates.append(kw))
        ns["cmd_supervise"]("sb-1")
        self.assertTrue((box.state / "stop-sb-1").exists())
        self.assertTrue(any(u.get("state") == "ended" for u in updates), updates)


class P2MatchUsesRecordedSettings(unittest.TestCase):
    def test_a_standby_booted_with_a_nondefault_option_is_not_claimed_by_default(
        self,
    ) -> None:
        box = T.Box(self)
        ns = box_ns(self, box)
        s = box.standby(ns, given=["profile"])
        self.assertIn("profile", ns["_warm_mismatch"](T.up_args(), s) or "")

    def test_a_standby_that_records_no_options_is_not_claimed(self) -> None:
        box = T.Box(self)
        ns = box_ns(self, box)
        s = box.standby(ns)
        del s["standby"]["given"]
        self.assertIsNotNone(ns["_warm_mismatch"](T.up_args(), s))

    def test_a_changed_runtime_receipt_changes_the_kit_id(self) -> None:
        box = T.Box(self)
        ns = box_ns(self, box)
        (box.root / "R").mkdir()
        (box.root / "R/machine.json").write_text(
            '{"runtime_base": {"inventory_sha256": "a"}}'
        )
        k1 = ns["_warm_kit_id"]()
        (box.root / "R/machine.json").write_text(
            '{"runtime_base": {"inventory_sha256": "b"}}'
        )
        self.assertNotEqual(k1, ns["_warm_kit_id"]())


class ClaimFakes:
    """what _up_warm reads, faked: the session store is box's; publication is recorded"""

    def __init__(self, test: unittest.TestCase, box: T.Box, wrote: bool = True) -> None:
        self.published, self.box = [], box
        ctl = box.root / "ctl"
        ctl.mkdir(exist_ok=True)
        staged = box.root / "staged"
        (staged / "expanded").mkdir(parents=True, exist_ok=True)

        def write_session(
            s: Record,
            fields: tuple[str, ...] | None = None,
            expect: Record | None = None,
        ) -> bool:
            cur = box.read() or {}
            if (
                not wrote
                or cur.get("id") != s.get("id")
                or any(cur.get(k) != v for k, v in (expect or {}).items())
            ):
                return False
            box.put(s, alive=True)
            return True

        self.fakes: Record = dict(
            _resolve_caller_app=lambda a, name: str(box.app),
            _standby_lock=lambda dv, t: os.open(
                box.state / "claim.lock", os.O_RDWR | os.O_CREAT
            ),
            launch_controller_done=lambda run: None,
            phases=lambda p: {},
            RELAUNCH_MIN_REMAINING_S=60,
            own_app_run=lambda s: box.root,
            stage_app=lambda app: (
                str(staged),
                "dig",
                {
                    "app_name": "IceCubes.app",
                    "bundle_id": "b",
                    "executable": "e",
                    "embedded_js_bundle": None,
                },
            ),
            _standby_rules_key=lambda: "r",
            _standby_decisions=lambda *a: {"x": 1},
            _launch_module=lambda: None,
            _standby_refusal=lambda prof, want, learned: None,
            _learned_all=lambda: {},
            _webgl_saved=lambda bid: "",
            app_data_store=lambda bid: None,
            H=SimpleNamespace(app_info=lambda app: {}, launch_settings=lambda a: {}),
            control_dir=lambda own: (os.open(ctl, os.O_RDONLY), ctl),
            write_session=write_session,
            control_write=lambda fd, name, body: self.published.append(body),
            _process_age_s=lambda: 0.1,
            CANON=box.canon,
            launch_bound_minutes=None,
        )


def claimable(box: T.Box, ns: Record, sid: str = "sb-1") -> Record:
    s = box.standby(ns, sid=sid)
    s.update(
        run=str(box.root / "run"),
        app={"receipt_sha256": "dig", "dir": str(box.root / "staged")},
    )
    s["standby"]["profile_decisions"] = {
        "rules": "r",
        "receipt_sha256": "dig",
        "decisions": {"x": 1},
    }
    box.put(s)
    return s


class P2ClaimCommitsTheObservedRecord(unittest.TestCase):
    def test_a_successor_standby_is_not_claimed_for_the_first(self) -> None:
        box = T.Box(self)
        cf = ClaimFakes(self, box)
        ns = box_ns(self, box, _real_claim=True, **cf.fakes)
        claimable(box, ns, sid="sb-2")
        a = T.up_args(no_wait=True)
        a._pool_expect = "sb-1"
        with self.assertRaises(Fail):
            ns["_up_warm"](a)
        self.assertEqual(cf.published, [])

    def test_a_refused_state_write_publishes_nothing(self) -> None:
        box = T.Box(self)
        cf = ClaimFakes(self, box, wrote=False)
        ns = box_ns(self, box, _real_claim=True, **cf.fakes)
        claimable(box, ns)
        with self.assertRaises(Fail):
            ns["_up_warm"](T.up_args(no_wait=True))
        self.assertEqual(cf.published, [])

    def test_the_result_never_reports_a_successor(self) -> None:
        box = T.Box(self)
        cf = ClaimFakes(self, box)
        ns = box_ns(self, box, _real_claim=True, **cf.fakes)
        claimable(box, ns)
        real = cf.fakes["control_write"]

        def publish(fd: int, name: str, body: Record) -> None:
            real(fd, name, body)
            box.put(
                {"id": "other", "state": "ready", "ui": True, "ready_at": time.time()}
            )

        ns["control_write"] = publish
        try:
            out = ns["_up_warm"](T.up_args(timeout=1))
        except Fail as error:
            out = error.extra
        self.assertNotEqual(out.get("session"), "other")

    def test_a_concurrent_claim_is_busy_not_a_discard(self) -> None:
        box = T.Box(self)
        ns = box_ns(self, box)
        box.standby(ns)
        box.claim_result = Fail(
            "busy", "another claim of this device's standby is in progress"
        )
        with self.assertRaises(Fail) as cm:
            ns["_pool_up"](T.up_args())
        self.assertEqual(cm.exception.kind, "busy")
        self.assertEqual(box.stops, [])


class P2RefillKeepsTheVerifiedApp(unittest.TestCase):
    def test_the_refill_names_the_staged_copy_once_the_member_snapshot_is_gone(
        self,
    ) -> None:
        box = T.Box(self)
        ns = box_ns(self, box, DEVICE="a-1")
        staged = box.root / "apps" / "b-dig"
        (staged / "expanded" / "IceCubes.app").mkdir(parents=True, exist_ok=True)
        (staged / "expanded" / "IceCubes.app" / "Info.plist").write_bytes(b"x")
        s = {
            "id": "s",
            "app": {
                "source": str(box.root / "gone.app"),
                "dir": str(staged),
                "app_name": "IceCubes.app",
                "receipt_sha256": "dig",
            },
            "ready_at": 1,
            "ui": True,
        }
        got = ns["_pool_refill_eligible"](s, {"ok": True})
        self.assertEqual(got, str(staged / "expanded" / "IceCubes.app"))

    def test_a_reference_outside_the_staged_apps_is_refused(self) -> None:
        box = T.Box(self)
        ns = box_ns(self, box)
        outside = box.root / "elsewhere" / "IceCubes.app"
        outside.mkdir(parents=True)
        (outside / "Info.plist").write_bytes(b"x")
        req = {
            "token": "t",
            "app": str(outside),
            "kit": ns["_warm_kit_id"](),
            "t": time.time(),
            "boot_id": "boot-1",
        }
        (box.state / "pool-refill.json").write_text(json.dumps(req))
        why, _ = ns["_pool_refill_decision"]("t")
        self.assertIn("staged", why or "")


class P2RequestsExpire(unittest.TestCase):
    def setUp(self) -> None:
        self.box = T.Box(self)
        self.ns = box_ns(self, self.box)
        staged = self.box.root / "apps" / "b-dig" / "expanded" / "IceCubes.app"
        staged.mkdir(parents=True, exist_ok=True)
        (staged / "Info.plist").write_bytes(b"x")
        self.req = {
            "token": "t",
            "app": str(staged),
            "kit": self.ns["_warm_kit_id"](),
            "t": time.time(),
            "boot_id": "boot-1",
            "after_session": None,
        }

    def put(self, **kw: object) -> None:
        (self.box.state / "pool-refill.json").write_text(
            json.dumps(dict(self.req, **kw))
        )

    def test_a_fresh_request_stands(self) -> None:
        self.put()
        self.assertIsNone(self.ns["_pool_refill_decision"]("t")[0])

    def test_an_old_request_is_refused(self) -> None:
        self.put(t=time.time() - 3600)
        self.assertIn("old", self.ns["_pool_refill_decision"]("t")[0] or "")

    def test_a_previous_boots_request_is_refused(self) -> None:
        self.put(boot_id="boot-0")
        self.assertIn("boot", self.ns["_pool_refill_decision"]("t")[0] or "")

    def test_a_request_after_another_session_is_refused(self) -> None:
        self.put(after_session="s-old")
        self.box.put({"id": "s-new", "state": "ended"}, alive=False)
        self.assertIsNotNone(self.ns["_pool_refill_decision"]("t")[0])

    def test_a_spawn_failure_withdraws_the_request(self) -> None:
        def boom(*a: object, **k: object) -> None:
            raise OSError("no fork")

        ns = box_ns(
            self,
            self.box,
            subprocess=SimpleNamespace(Popen=boom, DEVNULL=-3, STDOUT=-2),
        )
        s = {
            "id": "s1",
            "app": {"source": str(self.box.app)},
            "ready_at": 1,
            "ui": True,
        }
        ns["_pool_refill_eligible"] = lambda s, out: self.req["app"]
        out = ns["_pool_request_refill"](s, {"ok": True}, ns["_pool_epoch"]())
        self.assertFalse((self.box.state / "pool-refill.json").exists())
        self.assertIn("skipped", out)

    def test_a_host_lock_miss_withdraws_only_its_own_request(self) -> None:
        self.put()
        fd = os.open(self.box.agent / "devices" / "pool.lock", os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.addCleanup(os.close, fd)
        self.ns["_pool_refill"](SimpleNamespace(token="t"))
        self.assertFalse((self.box.state / "pool-refill.json").exists())
        self.put(token="newer")
        self.ns["_pool_refill"](SimpleNamespace(token="t"))
        self.assertTrue((self.box.state / "pool-refill.json").exists())


class P2ClaimLifetime(unittest.TestCase):
    def test_a_claim_longer_than_the_standby_has_left_launches_plain(self) -> None:
        box = T.Box(self)
        ns = box_ns(self, box)
        s = box.standby(ns)
        s["app_seconds"] = 300  # 5 min bound, 23 min asked
        self.assertIn("left", ns["_warm_mismatch"](T.up_args(minutes=23), s) or "")

    def test_no_wait_does_not_wait_for_a_booting_standby(self) -> None:
        box = T.Box(self)
        ns = box_ns(self, box)
        box.standby(ns, state="booting")
        ns["_pool_wait_standby"] = lambda s, deadline: self.fail("waited")
        self.assertIsNone(ns["_pool_up"](T.up_args(no_wait=True)))

    def test_the_first_frame_wait_follows_the_claim(self) -> None:
        box = T.Box(self)
        ns = box_ns(self, box)
        now = 1000.0
        s = {
            "ui_timeout": 300,
            "standby": {
                "claimed_at": now,
                "claim_ui_timeout": 5,
                "claim_bound_end": now + 60,
            },
        }
        self.assertEqual(ns["_claim_ui_deadline"](s, now), now + 5)
        s["standby"].update(claim_ui_timeout=600)
        self.assertEqual(ns["_claim_ui_deadline"](s, now), now + 60)

    def test_the_claim_bound_also_ends_a_launch_still_starting(self) -> None:
        box = T.Box(self)
        ns = box_ns(self, box)
        stop = box.state / "stop-x"
        reasons = []
        ns["_claim_bound_check"](
            {"state": "launching", "standby": {"claim_bound_end": 1}},
            stop,
            lambda **kw: reasons.append(kw),
        )
        self.assertTrue(stop.exists())


class P2MemoryIsReserved(unittest.TestCase):
    def setUp(self) -> None:
        self.box = T.Box(self)
        staged = self.box.root / "apps" / "b-dig" / "expanded" / "IceCubes.app"
        staged.mkdir(parents=True, exist_ok=True)
        (staged / "Info.plist").write_bytes(b"x")
        self.app = str(staged)

    def decide(
        self, avail: float | None, booting: int = 0, cgroup: float | None = None
    ) -> str | None:
        ns = box_ns(self, self.box, _mem_available_gb=lambda: avail, _pool_memory=None)
        ns["_pool_psi_some10"] = lambda: 0.0
        ns["_pool_cgroup_headroom_gb"] = lambda: cgroup
        os.environ["FROSTLINE_WARM_POOL"] = "3"
        self.addCleanup(os.environ.pop, "FROSTLINE_WARM_POOL", None)
        for i in range(booting):
            pool_standby(self.box, f"b-{i}", f"boot-{i}", 5, state="booting")
        (self.box.state / "pool-refill.json").write_text(
            json.dumps(
                {
                    "token": "t",
                    "app": self.app,
                    "kit": ns["_warm_kit_id"](),
                    "t": time.time(),
                    "boot_id": "boot-1",
                }
            )
        )
        return ns["_pool_refill_decision"]("t")[0]

    def test_room_for_one(self) -> None:
        self.assertIsNone(self.decide(4.0))

    def test_a_booting_standby_holds_its_share(self) -> None:
        self.assertIn("memory", self.decide(4.0, booting=1) or "")

    def test_unknown_memory_starts_no_refill(self) -> None:
        self.assertIn("memory", self.decide(None) or "")

    def test_a_tight_service_cgroup_starts_no_refill(self) -> None:
        self.assertIn("cgroup", self.decide(20.0, cgroup=0.5) or "")

    def test_pressure_expiry_never_blocks_on_a_claimant(self) -> None:
        box = self.box
        ns = box_ns(self, box)
        box.put({"id": "sb", "state": "standby", "standby": {}})
        fd = os.open(box.state / "standby-claim.lock", os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.addCleanup(os.close, fd)
        ns["control_dir"] = lambda own: (_ for _ in ()).throw(OSError())
        done = []
        t = threading.Thread(
            target=lambda: done.append(
                ns["_standby_expire"](
                    {"id": "sb"}, None, lambda **kw: None, "memory pressure"
                )
            ),
            daemon=True,
        )
        t.start()
        t.join(2)
        self.assertTrue(done, "pressure expiry waited for the claimant's lock")


class P2Config(unittest.TestCase):
    def read(
        self,
        body: str | None = None,
        mode: int = 0o644,
        kind: str = "file",
        env: str | None = None,
    ) -> Record:
        box = T.Box(self)
        f = box.root / "etc-warm-pool"
        if kind == "file" and body is not None:
            f.write_text(body)
            os.chmod(f, mode)
        elif kind == "dir":
            f.mkdir()
        ns = box_ns(self, box, WARM_POOL_FILE=f)
        ns["WARM_POOL_FILE"] = f
        os.environ.pop("FROSTLINE_WARM_POOL", None)
        return ns["warm_pool_config"]()

    def test_absent_is_the_default(self) -> None:
        self.assertEqual(
            self.read()["size"], 1
        )  # root 12-13: one standby on a box with the memory (the fixture's 15.6 GiB)

    def test_off(self) -> None:
        c = self.read("0")
        self.assertEqual((c["size"], c.get("error")), (0, None))

    def test_invalid_present_policy_is_an_error_and_off(self) -> None:
        for body in ("", "1 inf", "1 nan", "1 2000", "1 10 extra", "x", "-1"):
            c = self.read(body)
            self.assertEqual(c["size"], 0, body)
            self.assertTrue(c.get("error"), body)

    def test_a_member_writable_or_odd_file_is_refused(self) -> None:
        self.assertTrue(self.read("1", mode=0o666).get("error"))
        self.assertTrue(self.read(kind="dir").get("error"))

    def test_an_unreadable_file_is_an_error_not_the_default(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root reads any file")
        c = self.read("1", mode=0o000)
        self.assertEqual(c["size"], 0)
        self.assertTrue(c.get("error"))

    def test_down_with_an_invalid_policy_spawns_nothing(self) -> None:
        box = T.Box(self)
        f = box.root / "wp"
        f.write_text("1 inf")
        spawned = []
        ns = box_ns(
            self,
            box,
            WARM_POOL_FILE=f,
            subprocess=SimpleNamespace(
                Popen=lambda *a, **k: spawned.append(a), DEVNULL=-3, STDOUT=-2
            ),
        )
        ns["WARM_POOL_FILE"] = f
        os.environ.pop("FROSTLINE_WARM_POOL", None)  # the file is the policy here
        s = {"id": "s1", "app": {"source": str(box.app)}, "ready_at": 1, "ui": True}
        out = ns["_pool_request_refill"](s, {"ok": True}, ns["_pool_epoch"]())
        self.assertEqual(spawned, [])
        self.assertTrue((out or {}).get("error") or (out or {}).get("skipped"))


class P3NoForeignMetadata(unittest.TestCase):
    def test_a_full_pool_reason_names_no_device(self) -> None:
        box = T.Box(self)
        ns = box_ns(self, box)
        staged = box.root / "apps" / "b-dig" / "expanded" / "IceCubes.app"
        staged.mkdir(parents=True, exist_ok=True)
        (staged / "Info.plist").write_bytes(b"x")
        pool_standby(box, "secret-dev", "sb", 5)
        (box.state / "pool-refill.json").write_text(
            json.dumps(
                {
                    "token": "t",
                    "app": str(staged),
                    "kit": ns["_warm_kit_id"](),
                    "t": time.time(),
                    "boot_id": "boot-1",
                }
            )
        )
        why = ns["_pool_refill_decision"]("t")[0]
        self.assertIn("full", why)
        self.assertNotIn("secret-dev", why)


if __name__ == "__main__":
    unittest.main()
