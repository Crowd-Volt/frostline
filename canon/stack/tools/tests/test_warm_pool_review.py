"""lab 3 v198: regression tests for the twelve findings of REVIEW-1266 (the warm pool manager's one review). Each class names its
finding; each test failed on 281d5a627 (before the fixes) and passes after. The fake host is test_warm_pool_auto's Box."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import sys
import threading
import time
import unittest
from argparse import Namespace
from collections.abc import Generator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import test_warm_pool_auto as T  # noqa: E402
from frostline_commands.host import Host  # noqa: E402
from frostline_commands.lifecycle import _down_all  # noqa: E402

Record = dict[str, Any]

T.NAMES.update(
    {
        "capacity_check",
        "own_live_devices",
        "cmd_supervise",
        "_standby_expire",
        "_claim_ui_deadline",
        "_same_session",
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
    ):  # B9: the pool is opt-in; these reviews run with an admin's "1"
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
    (box.agent / "devices" / device / "owner.json").write_text(
        json.dumps({"user": owner})
    )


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
                sorted(
                    x.name
                    for x in (box.agent / "devices" / d).iterdir()
                    if x.name.startswith("stop-")
                ),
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
        _s, e1 = ns["_pool_down_cancel"]()
        ns["_pool_down_cancel"]()  # a second named down
        s = {
            "id": "s1",
            "app": {"source": str(box.app), "dir": str(box.root)},
            "ready_at": 1,
            "ui": True,
        }
        out = ns["_pool_request_refill"](s, {"ok": True}, e1)
        self.assertFalse((box.state / "pool-refill.json").exists())
        self.assertIn("skipped", out or {"skipped": 1})

    def test_a_down_that_cannot_take_the_pool_lock_does_not_go_on(self) -> None:
        box = T.Box(self)
        ns = box_ns(self, box)
        box.put({"id": "s1", "state": "ready"})
        fd = os.open(box.state / "pool.lock", os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.addCleanup(os.close, fd)
        with self.assertRaises(Fail) as cm:
            ns["_pool_down_cancel"]()
        self.assertEqual(cm.exception.kind, "busy")

    def test_bulk_down_withdraws_pending_requests_and_asks_for_no_refill(self) -> None:
        box = T.Box(self, device="a-1")
        box.put({"id": "live", "state": "ready"}, device="a-1")
        (box.agent / "devices/a-2").mkdir()
        (box.agent / "devices/a-2/pool-refill.json").write_text(
            json.dumps({"token": "x", "t": time.time()})
        )
        argvs = []

        def run(argv: list[str], **kw: object) -> SimpleNamespace:
            argvs.append(argv)
            return SimpleNamespace(stdout=json.dumps({"ok": True}), stderr="")

        ps = ModuleType("frostline_ps")
        vars(ps).update(
            wait_gone=lambda *a, **k: (True, 0.0, [], []),
            scan=lambda: [],
            table=lambda a, b: {"leftover": []},
        )
        sys.modules["frostline_ps"] = ps
        self.addCleanup(sys.modules.pop, "frostline_ps", None)
        rows = [
            {
                "device": "a-1",
                "session": "live",
                "app": "x",
                "prefix": "/p1",
                "owner": None,
            }
        ]
        ns = box_ns(
            self,
            box,
            _ps_sessions=lambda include_internal=True: rows,
            subprocess=SimpleNamespace(
                run=run, TimeoutExpired=TimeoutError, DEVNULL=-3
            ),
        )
        _down_all(Host(ns), Namespace(timeout=5, wait=True))
        self.assertTrue(argvs and all("--no-refill" in a for a in argvs), argvs)
        self.assertFalse((box.agent / "devices/a-2/pool-refill.json").exists())

    def test_an_unclaimed_standby_does_not_make_the_team_default_ambiguous(
        self,
    ) -> None:
        box = T.Box(self, device="a-1")
        box.put({"id": "app", "state": "ready"}, device="a-1")
        pool_standby(box, "a-2", "sb", 5, owner="bob")
        (box.agent / "devices/a-1/owner.json").write_text('{"user": "bob"}')
        ns = box_ns(
            self,
            box,
            MULTI=True,
            CALLER="bob",
            USERS=SimpleNamespace(
                read_owner=lambda d: json.loads((Path(d) / "owner.json").read_text())[
                    "user"
                ]
            ),
        )
        self.assertEqual(ns["own_live_devices"](), ["a-1"])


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


class P2OwnerChangedDuringUp(unittest.TestCase):
    def test_a_replaced_owner_is_neither_discarded_nor_reported(self) -> None:
        box = T.Box(self)
        ns = box_ns(self, box, MULTI=True, CALLER="bob")
        box.standby(ns, owner="alice")
        a = T.up_args()
        self.assertIsNone(ns["_pool_up"](a))
        self.assertEqual(box.stops, [])
        self.assertNotIn("standby_session", a._warm)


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

    def test_a_member_at_the_device_cap_cannot_claim_a_standby(self) -> None:
        """the claim turns the standby into one of the member's devices: it is counted and
        published under _member_cap_held, so a member at the cap is refused before publication"""
        box = T.Box(self)
        cf = ClaimFakes(self, box)
        ns = box_ns(self, box, _real_claim=True, **cf.fakes)
        claimable(box, ns)
        held: list[object] = []

        @contextlib.contextmanager
        def at_cap(device: object) -> Generator[None]:
            held.append(device)
            raise Fail("full", "device cap reached (3)")
            yield

        ns["_member_cap_held"] = at_cap
        with self.assertRaises(Fail) as caught:
            ns["_up_warm"](T.up_args(no_wait=True))
        self.assertEqual(caught.exception.kind, "full")
        self.assertEqual(held, [ns["DEVICE"]])
        self.assertEqual(cf.published, [])
        self.assertEqual((box.read() or {}).get("state"), "standby")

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

    def test_down_never_adopts_a_successor_record(self) -> None:
        box = T.Box(self)
        ns = box_ns(self, box)
        box.put({"id": "new", "state": "standby"})
        self.assertEqual(
            ns["_same_session"]({"id": "old", "state": "ready"})["id"], "old"
        )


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
        self.ns["_pool_refill"](SimpleNamespace(sid="t"))
        self.assertFalse((self.box.state / "pool-refill.json").exists())
        self.put(token="newer")
        self.ns["_pool_refill"](SimpleNamespace(sid="t"))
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
            self.read()["size"], 0
        )  # B9 ruling: off unless an admin turns it on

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
    def test_a_member_sees_only_their_own_holder_rows(self) -> None:
        box = T.Box(self)
        ns = box_ns(self, box, MULTI=True, CALLER="bob")
        rows = [
            {"device": "a-1", "owner": "bob", "app": "Mine"},
            {"device": "a-2", "owner": "alice", "app": "Secret", "pool": True},
            {"device": "a-3", "owner": "alice", "app": "Other"},
        ]
        out = ns["_visible_holders"](rows)
        self.assertNotIn("Secret", json.dumps(out))
        self.assertNotIn("a-2", json.dumps(out))

    def test_bulk_down_names_no_foreign_pool_standby(self) -> None:
        box = T.Box(self, device="a-1")
        pool_standby(box, "alice-dev", "sb", 5, owner="alice")
        ps = ModuleType("frostline_ps")
        vars(ps).update(
            wait_gone=lambda *a, **k: (True, 0.0, [], []),
            scan=lambda: [],
            table=lambda a, b: {"leftover": []},
        )
        sys.modules["frostline_ps"] = ps
        self.addCleanup(sys.modules.pop, "frostline_ps", None)
        rows = [
            {
                "device": "alice-dev",
                "session": "sb",
                "app": "Settings",
                "prefix": "/p",
                "owner": "alice",
            }
        ]
        ns = box_ns(
            self,
            box,
            MULTI=True,
            CALLER="bob",
            _ps_sessions=lambda include_internal=True: rows,
            subprocess=SimpleNamespace(
                run=lambda *a, **k: None, TimeoutExpired=TimeoutError, DEVNULL=-3
            ),
        )
        out = _down_all(Host(ns), Namespace(timeout=5, wait=True))
        self.assertNotIn("alice-dev", json.dumps(out))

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
