"""lab 3 v197: the warm pool manager. A plain `up` on a named device claims that device's
standby when its settings match and falls back to a plain launch (discarding the standby) when they do not; every `up` option is
classified; a `down` asks for a refill that runs only while the request stands, the device is free, the pool has room and the
host has memory; a standby never crosses members; capacity evicts standbys before refusing; a launch that never ran its app
trains no learned-services row (v196 finding)."""

from __future__ import annotations

import ast
import contextlib
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import frostline_sessions as SS  # noqa: E402
import session_store_fake as SSF  # noqa: E402
from warm_pool_fixture import load  # noqa: E402

Record = dict[str, Any]

NAMES = {
    "warm_pool_config",
    "_warm_kit_id",
    "_warm_env_settings",
    "_warm_given",
    "_warm_mismatch",
    "_pool_lock",
    "_launch_lock",
    "_pool_request_path",
    "_pool_cancel_request",
    "_standby_stop",
    "_pool_discard",
    "_pool_wait_standby",
    "_pool_up",
    "_pool_psi_some10",
    "_pool_memory",
    "_pool_standbys",
    "_pool_refill_eligible",
    "_pool_request_refill",
    "_pool_refill_decision",
    "_pool_evict_for_capacity",
    "_session_bound_end",
    "_claim_bound_check",
    "_standby_variant_refused",
    "_pool_epoch",
    "_pool_refill",
    # lab 3 v198 (REVIEW-1266)
    "_pool_withdraw",
    "_pool_staged_app",
    "_member_view",
    "_visible_holders",
    "_device_trust_roots",
    "_warm_trust_digest",
    "warm_pool_file_read",
    "_pool_cgroup_headroom_gb",
    "_claim_ui_deadline",
    "_pool_reclaim_path",
    "_pool_should_yield",
    "_proc_start_wall",
    "_pool_default",  # root 12-13
    "_pool_slot_why",
    "_room_why",
    "_free_standby",  # root 12-13: a solo up beside free standbys
    "busy_if_devices",
    "auto_slot",
}
CONSTS = {
    "STANDBY_BOOTING",
    "WARM_POOL_DEFAULT",
    "WARM_POOL_MIN_MEM_GB",
    "WARM_POOL_CLAIM_MINUTES",
    "STANDBY_COST_GB",
    "POOL_PSI_REFILL",
    "POOL_PSI_EXPIRE",
    "POOL_LOCK_WAIT_S",
    "WARM_PLAIN_ONLY",
    "WARM_DEFAULT_ONLY",
    "WARM_CLAIM_OK",
    "WARM_ENV_IGNORED",
    "DEVICE_RAM_GB",
    "RAM_RESERVE_GB",
    "POOL_REQUEST_TTL_S",
    "WARM_POOL_IDLE_MAX_MIN",
}


def go_down_begin(ns: Record, state: Path) -> int:
    """the Go core's stop begin (adapters/hostfacts.Stopper.Begin) as the pool sees it: under the device's pool lock, the refill
    request withdrawn and the epoch bumped. stophost_test.go pins the Go side to these same files."""
    fd = os.open(state / "pool.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        ns["_pool_cancel_request"]()
        return ns["_pool_epoch"](bump=True)
    finally:
        os.close(fd)


class Fail(Exception):
    def __init__(self, kind: str, message: str, **extra: object) -> None:
        super().__init__(message)
        self.kind = kind
        self.extra: Record = extra


def _tree() -> ast.Module:
    return ast.parse((HERE.parent / "frostline_core.py").read_text())


def _load(**fakes: object) -> Record:
    ns: Record = {
        "os": os,
        "re": re,
        "json": json,
        "time": time,
        "hashlib": hashlib,
        "fcntl": fcntl,
        "Path": Path,
        "sys": sys,
        "Fail": Fail,
        "contextlib": contextlib,
        "CLI_FILE": str(HERE.parent / "frostline_core.py"),
        "subprocess": __import__("subprocess"),
        "math": __import__("math"),
        "MULTI": False,
        "CALLER": None,
        "DEVICE_MAX": 16,
        "BG_DEVICE": "bgcache",
        "LS_DEVICE": "lsprep",
        "DEFAULT_UP_TIMEOUT": 4,
    }
    ns.update(fakes)
    return load(HERE.parent / "frostline_core.py", NAMES, CONSTS, ns)


class Box:
    """a fake host: AGENT_ROOT/devices/<name>, one session per device, a kit"""

    def __init__(self, test: unittest.TestCase, device: str = "a-1") -> None:
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        old = os.umask(0o002)
        test.addCleanup(os.umask, old)
        self.root = Path(tmp.name)
        self.agent = self.root / "agent"
        self.device = device
        self.state = self.agent / "devices" / device
        self.state.mkdir(parents=True)
        self.canon = self.root / "kit" / "stack"
        for f in (
            "runner/launch.py",
            "runner/run.py",
            "runner/run.sh",
            "tools/frostline_core.py",
            "core.json",
        ):
            (self.canon / f).parent.mkdir(parents=True, exist_ok=True)
            (self.canon / f).write_text("v1 " + f)
        (self.root / "kit" / "KIT-MANIFEST.sha256").write_text("m1")
        self.app = (
            self.root / "apps" / "b-dig" / "expanded" / "IceCubes.app"
        )  # v198: as staged (the refill names the staged copy)
        self.app.mkdir(parents=True)
        (self.app / "Info.plist").write_bytes(b"x")
        self.alive = set()  # session ids whose supervisor lives
        self.claims, self.stops, self.spawned = [], [], []
        self.claim_result = None
        self.mem = (True, {})
        self.holders = []
        self.max_devices = 5
        # a 16 GiB personal box (root 12-13: the pool's default and the arbiter's slots)
        self.mem_total, self.team, self.arbiter = 15.6, False, {}

    def put(self, s: Record, device: str | None = None, alive: bool = True) -> None:
        SSF.STORE.put(device or self.device, s)
        (self.alive.add if alive else self.alive.discard)(s["id"])

    def read(self, device: str | None = None) -> Record | None:
        return SSF.STORE.get(device or self.device)

    def ns(self, **over: object) -> Record:
        box = self

        def write_session(
            s: Record,
            fields: tuple[str, ...] | None = None,
            expect: Record | None = None,
        ) -> None:
            box.put(s, alive=s["id"] in box.alive)

        def up_warm(a: object) -> object:
            box.claims.append(a)
            if isinstance(box.claim_result, Fail):
                raise box.claim_result
            cur = box.read()
            assert cur is not None
            cur["standby"]["claimed_at"] = 1.0
            box.put(cur)
            return {"ok": True, "session": cur["id"], "state": "ready"}

        def stop_standby(
            state_dir: Path, s: Record, why: str, evict: bool = False
        ) -> object:
            box.stops.append((Path(state_dir).name, s["id"], why))
            box.alive.discard(s["id"])
            return True

        def live_sessions() -> object:
            out = []
            for p, x in sorted(SSF.STORE.docs.items()):
                if (
                    p != "@solo"
                    and x["id"] in box.alive
                    and x.get("state") not in ("ended", "failed")
                ):
                    out.append((p, x))
            return out

        fakes: Record = dict(
            STATE=self.state,
            AGENT_ROOT=self.agent,
            DEVICE=self.device,
            CANON=self.canon,
            RECIPE=self.canon / "core.json",
            FC=SimpleNamespace(
                _etc=lambda name: None, team_box=lambda unreadable=True: box.team
            ),
            _mem_total_gb=lambda: box.mem_total,
            _arbiter_status=lambda: box.arbiter,
            read_session=lambda: box.read(),
            write_session=write_session,
            supervisor_alive=lambda s: s.get("id") in box.alive,
            _up_warm=up_warm,
            killrun=lambda s, sig: [],
            reap_leftovers=lambda s: ([], []),
            own_app_run=lambda s: None,
            live_sessions=live_sessions,
            _session_device=lambda key: key,
            SS=SS,
            _mem_available_gb=lambda: 20.0,
            device_budget=lambda: {"max_devices": box.max_devices},
            _holders=lambda: list(box.holders),
            USERS=SimpleNamespace(read_owner=lambda d: None),
            parser=None,
            launch_up=None,
            R=self.root / "R",
            APPS=self.root / "apps",
            _boot_id=lambda: "boot-1",
            host_timezone=lambda: None,
            _device_trust_roots=lambda: None,
            _pool_cgroup_headroom_gb=lambda: None,
            WARM_POOL_FILE=self.root / "no-warm-pool",
            GATED=False,
            H=SimpleNamespace(launch_settings=lambda app: {}),
            _capacity_why=lambda b, held: None,
            _resolve_caller_app=lambda a, name: str(self.app),
        )
        fakes.update(over)
        ns = _load(**fakes)
        if "_standby_stop" not in over:
            ns["_standby_stop"] = stop_standby
        if "_pool_memory" not in over:
            ns["_pool_memory"] = lambda adding=0.0: box.mem
        for k in (
            "_device_trust_roots",
            "_pool_cgroup_headroom_gb",
        ):  # v198: host facts stay fakes unless a test asks
            if over.get(k, 1) is not None:
                ns[k] = over.get(k) or fakes[k]
        return ns

    def standby(
        self, ns: Record, state: str = "standby", sid: str = "sb-1", **sb: object
    ) -> Record:
        s = {
            "id": sid,
            "state": state,
            "t_up": time.time() - 5,
            "app_seconds": 4200,
            "standby": dict(
                {
                    "settings": ns["_warm_env_settings"](),
                    "owner": None,
                    "profile_app": str(self.app),
                    "given": [],
                },
                **sb,
            ),
        }
        self.put(s)
        return s


UP_DEFAULTS = dict(
    target="IceCubes",
    name=None,
    minutes=23,
    variant="",
    profile=None,
    timeout=None,
    time_scale=1,
    scale=None,
    no_wait=False,
    app=None,
    dev=False,
    metro=False,
    metro_url=None,
    metro_bundle_sha256=None,
    ui_timeout=None,
    app_arg=[],
    secrets=None,
    secret_env=[],
    appearance=None,
    language=None,
    locale=None,
    timezone=None,
    status_bar_941=False,
    status_bar_time=None,
    reduce_motion=None,
    non_blinking_cursor=None,
    autocorrect=None,
    prediction=None,
    auto_allow_alerts=False,
    keychain=False,
    keep_keychain=False,
    force=False,
    from_device=None,
    from_limit_mib=None,
    take_over_data=None,
    clear_state=False,
    exec_host=False,
    idle=None,
    ephemeral=False,
    standby=False,
    standby_idle=None,
    no_warm=False,
    location=None,
    sigtrace=False,
    cpus=None,
    slots=None,
    deadline=None,
)
GIVEN = {
    "name": "x",
    "label": "rt1",
    "variant": "device",
    "profile": "lean",
    "time_scale": 4,
    "scale": 1,
    "dev": True,
    "metro": True,
    "metro_url": "http://m",
    "metro_bundle_sha256": "ab",
    "app_arg": ["-x"],
    "secrets": "f",
    "secret_env": ["A"],
    "appearance": "dark",
    "language": "fr-FR",
    "locale": "fr_FR",
    "timezone": "UTC",
    "status_bar_941": True,
    "status_bar_time": "09:41",
    "reduce_motion": "on",
    "non_blinking_cursor": "on",
    "autocorrect": "off",
    "prediction": "off",
    "auto_allow_alerts": True,
    "from_device": "b",
    "from_limit_mib": 5,
    "take_over_data": "x",
    "exec_host": True,
    "idle": "5m",
    "location": "1,2",
    "sigtrace": True,
    "cpus": "2",
    "device_type": "iphone-17",
    "posture": "folded",
    "dev_overlay": "/tmp/provider-overlay",
    "fixture_route": ["route"],
    "project_origin": "http://project",
    "slots": 2,
    "deadline": 5,
    "xct": "x",
}


def up_args(**kw: object) -> SimpleNamespace:
    return SimpleNamespace(**dict(UP_DEFAULTS, **kw))


class CgroupHeadroom(unittest.TestCase):
    def test_a_refill_reads_the_slices_above_its_unit_not_the_core_services_own_cap(
        self,
    ) -> None:
        # lab 10 12-13: the refill runs in the core's service (MemoryMax 3 GiB, 2.3 GB left) and refused every standby, though
        # the standby boots in a unit of its own; a member's slice above it (a team box's ceiling) still counts
        import frostline_warm_pool as W

        with tempfile.TemporaryDirectory() as d:
            root, rel = (
                Path(d),
                "user.slice/user-1000.slice/user@1000.service/app.slice/frostline-core.service",
            )
            gib = 1 << 30
            for part, cap, cur in (
                ("user.slice", "max", 9 * gib),
                ("user.slice/user-1000.slice", str(10 * gib), 4 * gib),
                (rel, str(3 * gib), int(2.7 * gib)),
            ):
                (root / part).mkdir(parents=True, exist_ok=True)
                (root / part / "memory.max").write_text(cap + "\n")
                (root / part / "memory.current").write_text(f"{cur}\n")
            for mid in (
                "user.slice/user-1000.slice/user@1000.service",
                "user.slice/user-1000.slice/user@1000.service/app.slice",
            ):
                (root / mid / "memory.max").write_text("max\n")
                (root / mid / "memory.current").write_text("1\n")
            (root / "cgroup").write_text(f"0::/{rel}\n")

            def fake(*parts: object) -> Path:
                p = str(Path(*map(str, parts)))
                if p == "/proc/self/cgroup":
                    return root / "cgroup"
                return (
                    root / p.removeprefix("/sys/fs/cgroup").lstrip("/")
                    if p.startswith("/sys/fs/cgroup")
                    else Path(p)
                )

            with unittest.mock.patch.object(W, "Path", fake):
                self.assertEqual(
                    round(W._pool_cgroup_headroom_gb(W) or 0, 3), 6.0
                )  # the member's slice: 10 - 4, not the core's 0.3


class CoreBindings(unittest.TestCase):
    def test_every_warm_pool_name_in_core_calls_its_own_function(self) -> None:
        # frostline_core binds 45 names to the module's functions in one assignment: a list out of order calls the wrong one
        import functools

        os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent.parent))
        with tempfile.TemporaryDirectory() as st:
            os.environ.setdefault("FROSTLINE_STATE", st)
            import frostline_core as F
        bound = {
            k: v
            for k, v in vars(F).items()
            if isinstance(v, functools.partial) and v.func is F._warm_call
        }
        self.assertGreaterEqual(len(bound), 45)
        self.assertEqual(
            {k: v.args[0] for k, v in bound.items()}, {k: k for k in bound}
        )


class OptionTable(unittest.TestCase):
    def test_every_up_option_is_classified_once(self) -> None:
        os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent.parent))
        with tempfile.TemporaryDirectory() as st:
            os.environ.setdefault("FROSTLINE_STATE", st)
            import frostline_core as F

            u = F.parser()._subparsers._group_actions[0].choices["up"]
            dests = {a.dest for a in u._actions}
        ns = _load()
        tables = [
            set(ns["WARM_PLAIN_ONLY"]),
            set(ns["WARM_DEFAULT_ONLY"]),
            set(ns["WARM_CLAIM_OK"]),
        ]
        for d in dests:
            self.assertEqual(
                sum(d in t for t in tables),
                1,
                f"up option {d!r} is in {sum(d in t for t in tables)} warm-pool tables (want 1)",
            )
        self.assertNotIn("warm", dests)  # the opt-in flag is gone: claims are automatic
        self.assertIn("no_warm", dests)


class Mismatch(unittest.TestCase):
    def setUp(self) -> None:
        self.box = Box(self)
        self.ns = self.box.ns()
        self.s = self.box.standby(self.ns)

    def test_defaults_match(self) -> None:
        self.assertIsNone(self.ns["_warm_mismatch"](up_args(), self.s))
        for kw in (
            {"timeout": 9},
            {"ui_timeout": 9},
            {"no_wait": True},
            {"clear_state": True},
            {"keychain": True},
            {"force": True},
            {"ephemeral": True},
            {"minutes": 60},
            {"target": None, "app": "/x/A.app"},
        ):
            self.assertIsNone(self.ns["_warm_mismatch"](up_args(**kw), self.s), kw)

    def test_each_setting_that_differs_falls_back_and_says_which(self) -> None:
        for dest in self.ns["WARM_PLAIN_ONLY"] + self.ns["WARM_DEFAULT_ONLY"]:
            why = self.ns["_warm_mismatch"](up_args(**{dest: GIVEN[dest]}), self.s)
            self.assertIsNotNone(why, dest)
            self.assertIn("--" + dest.replace("_", "-"), why)
        self.assertIn(
            "--no-warm", self.ns["_warm_mismatch"](up_args(no_warm=True), self.s)
        )
        self.assertIn(
            "--minutes", self.ns["_warm_mismatch"](up_args(minutes=61), self.s)
        )
        self.assertIsNone(self.ns["_warm_mismatch"](up_args(time_scale=1), self.s))

    def test_kit_runtime_and_environment(self) -> None:
        (self.box.root / "kit" / "KIT-MANIFEST.sha256").write_text(
            "m2"
        )  # a kit switch (runtime or any kit file)
        self.assertIn("kit", self.ns["_warm_mismatch"](up_args(), self.s))
        (self.box.root / "kit" / "KIT-MANIFEST.sha256").write_text("m1")
        self.assertIsNone(self.ns["_warm_mismatch"](up_args(), self.s))
        os.environ["FROSTLINE_DEVICE_PROFILE"] = "lean"
        try:
            self.assertIn(
                "FROSTLINE_DEVICE_PROFILE", self.ns["_warm_mismatch"](up_args(), self.s)
            )
        finally:
            del os.environ["FROSTLINE_DEVICE_PROFILE"]
        os.environ["FROSTLINE_NO_PROGRESS"] = (
            "1"  # how the CLI prints is not a launch setting
        )
        try:
            self.assertIsNone(self.ns["_warm_mismatch"](up_args(), self.s))
        finally:
            del os.environ["FROSTLINE_NO_PROGRESS"]
        os.environ["FROSTLINE_ADMIT_RESERVE"] = (
            "4294967296"  # a team box's admission figure for this call (#2510), not a launch setting
        )
        try:
            self.assertIsNone(self.ns["_warm_mismatch"](up_args(), self.s))
        finally:
            del os.environ["FROSTLINE_ADMIT_RESERVE"]

    def test_claimed_standby(self) -> None:
        self.assertIn(
            "claimed",
            self.ns["_warm_mismatch"](
                up_args(), dict(self.s, standby=dict(self.s["standby"], claimed_at=1))
            ),
        )


class PoolUp(unittest.TestCase):
    def setUp(self) -> None:
        self.box = Box(self)
        self.ns = self.box.ns()

    def test_a_device_never_used_is_plain_without_touching_it(self) -> None:
        ns = self.box.ns(STATE=self.box.agent / "devices" / "fresh")
        a = up_args()
        self.assertIsNone(ns["_pool_up"](a))
        self.assertEqual(a._warm["path"], "plain")
        self.assertFalse((self.box.agent / "devices" / "fresh").exists())

    def test_every_up_bumps_the_epoch(self) -> None:
        self.ns["_pool_up"](up_args())
        self.ns["_pool_up"](up_args())
        self.assertEqual(self.ns["_pool_epoch"](), 2)

    def test_no_standby_is_plain_and_cancels_a_pending_refill(self) -> None:
        (self.box.state / "pool-refill.json").write_text('{"token": "t"}')
        a = up_args()
        self.assertIsNone(self.ns["_pool_up"](a))
        self.assertEqual(a._warm["path"], "plain")
        self.assertIn("no standby", a._warm["why"])
        self.assertFalse((self.box.state / "pool-refill.json").exists())

    def test_matching_ready_standby_is_claimed(self) -> None:
        self.box.standby(self.ns)
        a = up_args()
        out = self.ns["_pool_up"](a)
        self.assertEqual(out["warm"]["path"], "warm")
        self.assertEqual(len(self.box.claims), 1)
        self.assertEqual(self.box.stops, [])

    def test_mismatch_discards_then_plain(self) -> None:
        self.box.standby(self.ns)
        a = up_args(appearance="dark")
        self.assertIsNone(self.ns["_pool_up"](a))
        self.assertEqual(a._warm["path"], "plain")
        self.assertIn("--appearance", a._warm["why"])
        self.assertEqual(self.box.claims, [])
        self.assertEqual([x[1] for x in self.box.stops], ["sb-1"])
        self.assertIn("discard_s", a._warm)

    def test_no_warm_discards(self) -> None:
        self.box.standby(self.ns)
        a = up_args(no_warm=True)
        self.assertIsNone(self.ns["_pool_up"](a))
        self.assertEqual((a._warm["why"], len(self.box.stops)), ("--no-warm", 1))

    def test_booting_standby_is_waited_for_then_claimed(self) -> None:
        s = self.box.standby(self.ns, state="booting")
        calls = []

        def wait(sb: Record, deadline: float) -> Record:
            calls.append(sb["id"])
            cur = dict(s, state="standby")
            self.box.put(cur)
            return cur

        self.ns["_pool_wait_standby"] = wait
        a = up_args()
        out = self.ns["_pool_up"](a)
        self.assertEqual((calls, out["warm"]["path"]), (["sb-1"], "warm"))
        self.assertIn("waited_for_boot_s", out["warm"])

    def test_a_standby_the_supervisor_is_launching_is_waited_for(self) -> None:
        # lab 3 v197 MEASURED: a booting standby reads `launching` once its supervisor runs; it was taken for an ending one
        s = self.box.standby(self.ns, state="launching")

        def wait(sb: Record, deadline: float) -> Record:
            cur = dict(s, state="standby")
            self.box.put(cur)
            return cur

        self.ns["_pool_wait_standby"] = wait
        out = self.ns["_pool_up"](up_args())
        self.assertEqual(out["warm"]["path"], "warm")
        self.assertEqual(self.box.stops, [])

    def test_booting_standby_that_fails_is_discarded(self) -> None:
        s = self.box.standby(self.ns, state="booting")
        self.ns["_pool_wait_standby"] = lambda sb, deadline: dict(s, state="booting")
        a = up_args()
        self.assertIsNone(self.ns["_pool_up"](a))
        self.assertIn("did not get ready", a._warm["why"])
        self.assertEqual(len(self.box.stops), 1)

    def test_an_expiring_standby_is_waited_out_then_plain(self) -> None:
        self.box.standby(self.ns, state="stopping")
        waited = []
        self.ns["_standby_stop"] = lambda d, s, why: (
            waited.append(s["id"]) or self.box.alive.discard(s["id"]) or True
        )
        a = up_args()
        self.assertIsNone(self.ns["_pool_up"](a))
        self.assertIn("ending", a._warm["why"])
        self.assertEqual(waited, ["sb-1"])

    def test_expiry_won_the_claim_lock_falls_back(self) -> None:
        self.box.standby(self.ns)

        def lost(
            a: object,
        ) -> None:  # _standby_expire flipped the session first -> None: the claim is refused before publication
            cur = self.box.read()
            assert cur is not None
            cur["state"] = "stopping"
            self.box.put(cur)
            raise Fail("no-session", "this device has no free standby (state stopping)")

        self.ns["_up_warm"] = lost
        a = up_args()
        self.assertIsNone(self.ns["_pool_up"](a))
        self.assertIn("no-session", a._warm["why"])

    def test_claim_refused_before_publication_falls_back(self) -> None:
        self.box.standby(self.ns)
        self.box.claim_result = Fail("unsupported", "the app needs the Metal renderer")
        a = up_args()
        self.assertIsNone(self.ns["_pool_up"](a))
        self.assertIn("unsupported", a._warm["why"])
        self.assertEqual(len(self.box.stops), 1)

    def test_claim_that_failed_after_publication_is_the_up_failure(self) -> None:
        self.box.standby(self.ns)

        def boom(a: object) -> None:
            cur = self.box.read()
            assert cur is not None
            cur["state"] = "failed"
            self.box.put(cur)
            raise Fail("launch-failed", "the claimed app did not get ready")

        self.ns["_up_warm"] = boom
        with self.assertRaises(Fail) as cm:
            self.ns["_pool_up"](up_args())
        self.assertEqual(cm.exception.extra["warm"]["path"], "warm")
        self.assertEqual(self.box.stops, [])

    def test_another_live_session_is_left_to_the_busy_check(self) -> None:
        self.box.put({"id": "app-1", "state": "ready", "app": {}})
        a = up_args()
        self.assertIsNone(self.ns["_pool_up"](a))
        self.assertEqual(self.box.stops, [])


class Refill(unittest.TestCase):
    def setUp(self) -> None:
        # these tests run with an admin's "1" (the default depends on the box: test_config)
        before = os.environ.get("FROSTLINE_WARM_POOL")
        os.environ["FROSTLINE_WARM_POOL"] = "1"
        self.addCleanup(
            lambda: (
                os.environ.pop("FROSTLINE_WARM_POOL", None)
                if before is None
                else os.environ.__setitem__("FROSTLINE_WARM_POOL", before)
            )
        )
        self.box = Box(self)
        self.ns = self.box.ns()
        self.session: Record = {
            "id": "app-1",
            "state": "ended",
            "ready_at": 1.0,
            "app": {
                "source": str(self.box.app),
                "dir": str(self.box.app.parent.parent),
                "app_name": self.box.app.name,
            },
        }

    def request(
        self, ns: Record | None = None, **kw: object
    ) -> tuple[Record, list[Record]]:
        """a down step's refill request, with a return socket: the requests the core got on it"""
        import socket

        ns = ns or self.ns
        guard = ns["GUARD"]
        core, step = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(core.close)
        self.addCleanup(guard._RETURN.clear)
        guard._RETURN[:] = [step]
        epoch = kw.pop("_epoch", None)
        read_epoch = go_down_begin(ns, self.box.state)
        out = ns["_pool_request_refill"](
            dict(self.session, **kw),
            {"ok": True},
            read_epoch if epoch is None else epoch,
        )
        core.setblocking(False)
        asked = []
        while True:
            try:
                body, anc, _, _ = core.recvmsg(256, socket.CMSG_SPACE(4 * 4))
            except BlockingIOError:
                return out, asked
            self.assertEqual(anc, [])
            asked.append(json.loads(body))

    def test_down_writes_a_request_and_asks_the_core_for_the_refill(self) -> None:
        # one way to start a supervisor: the refill runs as the core's own step (pyruntime refill_linux_test.go), never
        # spawned by the down, so the standby it boots gets a control channel like any other
        spawned: list[object] = []
        self.ns["subprocess"] = SimpleNamespace(
            Popen=lambda *a, **k: spawned.append(a), DEVNULL=-3, STDOUT=-2
        )
        out, asked = self.request()
        req = json.loads((self.box.state / "pool-refill.json").read_text())
        self.assertEqual(
            (out["requested"], req["app"]), (req["token"], str(self.box.app))
        )
        self.assertEqual(asked, [{"refill": req["token"], "device": "a-1"}])
        self.assertEqual(spawned, [])
        self.assertIsNone(self.ns["_pool_refill_decision"](req["token"])[0])

    def test_a_step_with_no_return_socket_asks_for_no_refill(self) -> None:
        self.ns["GUARD"]._RETURN.clear()
        read_epoch = go_down_begin(self.ns, self.box.state)
        out = self.ns["_pool_request_refill"](
            dict(self.session), {"ok": True}, read_epoch
        )
        self.assertIn("no core", out["skipped"])
        self.assertFalse((self.box.state / "pool-refill.json").exists())

    def test_only_the_core_runs_the_refill(self) -> None:
        import subprocess

        here = Path(__file__).resolve().parent
        env = {k: v for k, v in os.environ.items() if not k.startswith("FROSTLINE_")}
        env.update(
            FROSTLINE_HOME=str(here.parent.parent.parent),
            FROSTLINE_STATE=str(self.box.agent),
            FROSTLINE_OUTPUT="json",
            FL_FAKE_SESSIONS=str(self.box.root / "fake-sessions.json"),
            PYTHONPATH=str(here / "fake_core"),
        )
        p = subprocess.run(
            [
                sys.executable,
                "-B",
                str(here.parent / "frostline.py"),
                "--device",
                "a-1",
                "_pool-refill",
                "18c2f-0a1b2c3d",
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
            cwd="/",
            check=False,
        )
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("unknown command _pool-refill", p.stdout + p.stderr)
        self.assertEqual(list(self.box.root.rglob("pool-refill.log")), [])

    def test_ineligible_downs_ask_for_nothing(self) -> None:
        cases: tuple[Record, ...] = (
            {"runner_error": "x"},
            {"ui": False},
            {"ready_at": None},
            {"xct": True},
            {"exec_host": {"idle_s": 1}},
            {"time_scale": {"n": 4}},
            {"standby": {"profile_app": "x"}},
            {"app": None},
        )
        for kw in cases:
            out, asked = self.request(**kw)
            self.assertIsNone(out, kw)
            self.assertEqual(asked, [])
        out, _ = self.request(
            standby={"claimed_at": 1.0}
        )  # a claimed standby is an ordinary session
        self.assertIn("requested", out)

    def test_pool_off(self) -> None:
        os.environ["FROSTLINE_WARM_POOL"] = "0"
        try:
            out, asked = self.request()
        finally:
            del os.environ["FROSTLINE_WARM_POOL"]
        self.assertIn("pool off", out["skipped"])
        self.assertEqual(asked, [])

    def test_config(self) -> None:
        cfg = self.ns["warm_pool_config"]
        os.environ.pop("FROSTLINE_WARM_POOL", None)
        self.assertEqual(  # root 12-13: one standby by default where the box has the memory for it
            (cfg()["size"], cfg()["idle_min"], cfg()["from"]),
            (1, 10.0, "default (MemTotal 15.6 GiB >= 12 GiB)"),
        )
        self.box.mem_total = (
            7.7  # an 8 GiB box fits 3 devices: a standby there is a third of one
        )
        self.assertEqual((cfg()["size"], cfg().get("error")), (0, None))
        self.assertIn("MemTotal 7.7 GiB < 12 GiB", cfg()["from"])
        self.box.mem_total, self.box.team = (
            15.6,
            True,
        )  # a team box: per-member pools, no cross-member eviction
        self.assertEqual(cfg()["size"], 0)
        self.assertIn("team box", cfg()["from"])
        self.box.mem_total, self.box.team = 7.7, False
        os.environ["FROSTLINE_WARM_POOL"] = (
            "1"  # an explicit policy wins over the floor
        )
        self.assertEqual((cfg()["size"], cfg()["idle_min"]), (1, 10.0))
        self.box.mem_total = 15.6
        os.environ["FROSTLINE_WARM_POOL"] = "0"  # and 0 turns it off
        self.assertEqual((cfg()["size"], cfg()["from"]), (0, "FROSTLINE_WARM_POOL"))
        del os.environ["FROSTLINE_WARM_POOL"]
        for raw, want in (
            ("3 5", (3, 5.0)),
            ("2", (2, 10.0)),
            ("x", (0, 10.0)),
            ("-1", (0, 10.0)),
            ("99", (16, 10.0)),
        ):
            os.environ["FROSTLINE_WARM_POOL"] = raw
            try:
                self.assertEqual((cfg()["size"], cfg()["idle_min"]), want, raw)
            finally:
                del os.environ["FROSTLINE_WARM_POOL"]

    def test_a_later_up_or_down_withdraws_the_request(self) -> None:
        out, _ = self.request()
        go_down_begin(self.ns, self.box.state)  # down racing the refill
        self.assertIn(
            "withdrawn", self.ns["_pool_refill_decision"](out["requested"])[0]
        )
        out, _ = self.request()
        self.ns["_pool_up"](up_args())  # an up first
        self.assertIn(
            "withdrawn", self.ns["_pool_refill_decision"](out["requested"])[0]
        )
        old, _ = self.request()
        new, _ = self.request()
        self.assertIn("newer", self.ns["_pool_refill_decision"](old["requested"])[0])
        self.assertIsNone(self.ns["_pool_refill_decision"](new["requested"])[0])

    def test_an_up_that_began_during_the_down_gets_no_refill(self) -> None:
        # pool.py's race: the down read the device, an up found it empty, then the down asked for a standby that held the device
        epoch = go_down_begin(self.ns, self.box.state)
        self.ns["_pool_up"](up_args())
        out = self.ns["_pool_request_refill"](self.session, {"ok": True}, epoch)
        self.assertIn("an up began", out["skipped"])
        self.assertFalse((self.box.state / "pool-refill.json").exists())

    def test_refill_boots_a_standby_with_the_pool_settings_or_withdraws_its_request(
        self,
    ) -> None:
        out, _ = self.request()
        booted = []

        class Parser:
            def parse_args(self, argv: list[str]) -> SimpleNamespace:
                return SimpleNamespace(argv=argv)

        ns = self.box.ns(
            parser=lambda: Parser(),
            launch_up=lambda a: booted.append(a) or {"ok": True, "session": "sb-2"},
        )
        res = ns["_pool_refill"](SimpleNamespace(token=out["requested"]))
        self.assertTrue(res["refilled"])
        argv = booted[0].argv
        self.assertEqual(argv[:4], ["up", "--standby", "--app", str(self.box.app)])
        self.assertEqual(
            argv[argv.index("--minutes") + 1], "70"
        )  # idle 10 + the 60 a claim may ask for
        self.assertEqual(booted[0]._pool["token"], out["requested"])
        self.assertFalse((self.box.state / "pool-refill.json").exists())
        out, _ = self.request()
        self.box.mem = (False, {"why": "memory: low"})
        res = ns["_pool_refill"](SimpleNamespace(token=out["requested"]))
        self.assertEqual((res["refilled"], res["why"]), (False, "memory: low"))
        self.assertFalse(
            (self.box.state / "pool-refill.json").exists()
        )  # a skip withdraws its own request

    def test_device_in_use_pool_full_memory_kit(self) -> None:
        out, _ = self.request()
        tok = out["requested"]
        self.box.put({"id": "app-2", "state": "booting"})
        self.assertIn("in use", self.ns["_pool_refill_decision"](tok)[0])
        self.box.put({"id": "app-2", "state": "ended"}, alive=False)
        self.assertIn(
            "another session", self.ns["_pool_refill_decision"](tok)[0]
        )  # v198 (REVIEW-1266 P2-8)
        self.box.put({"id": "app-1", "state": "ended"}, alive=False)
        other = {"id": "sb-9", "state": "standby", "t_up": 1, "standby": {"idle_s": 1}}
        self.box.put(other, device="a-2")
        self.assertIn("pool is full", self.ns["_pool_refill_decision"](tok)[0])
        os.environ["FROSTLINE_WARM_POOL"] = "2"
        try:
            self.assertIsNone(self.ns["_pool_refill_decision"](tok)[0])
            self.box.mem = (False, {"why": "memory pressure: PSI some avg10 3.0 %"})
            self.assertIn("pressure", self.ns["_pool_refill_decision"](tok)[0])
            self.box.mem = (True, {})
            self.box.holders = [{}] * 5
            self.assertIn("devices", self.ns["_pool_refill_decision"](tok)[0])
            self.box.holders = [
                {}
            ] * 4  # root 12-13: the last of 5 slots stays a real device's
            self.assertIn("leaves one free", self.ns["_pool_refill_decision"](tok)[0])
            self.box.holders = [{}] * 3
            self.assertIsNone(self.ns["_pool_refill_decision"](tok)[0])
            self.box.holders = []
            self.ns["device_budget"] = lambda: {
                "max_devices": 5,
                "device_ram_gb": 2.5,
            }  # no shared cache yet
            self.assertIn("shared cache", self.ns["_pool_refill_decision"](tok)[0])
            self.ns["device_budget"] = lambda: {"max_devices": 5, "device_ram_gb": 1.5}
            slots = {"free": True, "held": 1, "slots": 3, "box_held": 2, "box_slots": 8}
            for over in (
                {"slots": 2},
                {"box_held": 7},
                {"free": False},
            ):  # a team box: the arbiter's slots, both levels
                self.box.arbiter = dict(slots, **over)
                self.assertIn("arbiter", self.ns["_pool_refill_decision"](tok)[0], over)
            self.box.arbiter = slots
            self.assertIsNone(self.ns["_pool_refill_decision"](tok)[0])
            self.box.arbiter = {}
            (self.box.root / "kit" / "KIT-MANIFEST.sha256").write_text("m2")
            self.assertIn("kit changed", self.ns["_pool_refill_decision"](tok)[0])
        finally:
            del os.environ["FROSTLINE_WARM_POOL"]

    def test_memory_rule(self) -> None:
        box = Box(self)
        ns = box.ns(_mem_available_gb=lambda: 3.0)
        del ns["_pool_memory"]
        ns2 = _load(**{k: v for k, v in ns.items() if not k.startswith("__")})
        ok, facts = ns2["_pool_memory"](
            1.1
        )  # 3.0 - 1.1 < 2.5: a real device would no longer fit
        self.assertFalse(ok)
        self.assertIn("memory", facts["why"])
        self.assertTrue(
            ns2["_pool_memory"](0.0)[0] or ns2["_pool_psi_some10"]() is not None
        )


class Capacity(unittest.TestCase):
    def test_a_full_box_asks_the_pool_standbys_to_yield(self) -> None:
        """v198 (REVIEW-1266 P1-1): no stop marker is written for another device; the oldest pool standby's supervisor yields"""
        box = Box(self, device="a-1")
        ns = box.ns(_capacity_why=lambda b, held: None)
        ns["_pool_reclaim_path"] = lambda: box.agent / "devices" / "pool-reclaim.json"
        box.put(
            {
                "id": "sb-old",
                "state": "standby",
                "t_up": 10,
                "standby": {"idle_s": 1, "pool": {"token": "o"}},
            },
            device="a-2",
        )
        box.put(
            {
                "id": "sb-mine",
                "state": "standby",
                "t_up": 1,
                "standby": {"idle_s": 1, "pool": {"token": "m"}},
            },
            device="a-1",
        )
        ns["_capacity_why"] = lambda b, held: box.alive.discard("sb-old")  # it yielded
        self.assertEqual(ns["_pool_evict_for_capacity"]("full"), 1)
        self.assertEqual(box.stops, [])
        self.assertEqual(
            json.loads((box.agent / "devices" / "pool-reclaim.json").read_text())[
                "device"
            ],
            "a-1",
        )


class Bound(unittest.TestCase):
    def test_claim_ends_at_its_own_minutes(self) -> None:
        ns = _load()
        self.assertEqual(
            ns["_session_bound_end"]({"standby": {"claim_bound_end": 100.0}}, 500.0),
            100.0,
        )
        self.assertEqual(ns["_session_bound_end"]({}, 500.0), 500.0)
        with tempfile.TemporaryDirectory() as d:
            stop = Path(d) / "stop-x"
            got = []
            s = {"state": "ready", "standby": {"claim_bound_end": time.time() + 60}}
            ns["_claim_bound_check"](s, stop, lambda **kw: got.append(kw))
            self.assertFalse(stop.exists())
            s["standby"]["claim_bound_end"] = time.time() - 1
            ns["_claim_bound_check"](s, stop, lambda **kw: got.append(kw))
            self.assertTrue(stop.exists())
            self.assertIn("bound", got[0]["reason"])


class Options(unittest.TestCase):
    def test_standby_idle_needs_standby(self) -> None:
        ns = _load()
        with self.assertRaises(Fail):
            ns["_standby_variant_refused"](
                SimpleNamespace(standby=False, standby_idle="5", variant="")
            )
        ns["_standby_variant_refused"](
            SimpleNamespace(standby=True, standby_idle="5", variant="")
        )


if __name__ == "__main__":
    unittest.main()
