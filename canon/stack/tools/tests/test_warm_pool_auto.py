"""lab 3 v197: the warm pool manager. A plain `up` on a named device claims that device's
standby when its settings match and falls back to a plain launch (discarding the standby) when they do not; every `up` option is
classified; a `down` asks for a refill that runs only while the request stands, the device is free, the pool has room and the
host has memory; a standby never crosses members; capacity evicts standbys before refusing."""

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
import threading
import time
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import frostline_cliux as CU  # noqa: E402
import frostline_devices as DEV  # noqa: E402
import frostline_sessions as SS  # noqa: E402
import session_store_fake as SSF  # noqa: E402
from warm_pool_fixture import load  # noqa: E402

Record = dict[str, Any]
DEVICES = HERE.parent.parent / "devices"

NAMES = {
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
    "_pool_refill_decision",
    "_pool_decision_why",
    "_pool_evict_for_capacity",
    "_session_bound_end",
    "pool_minutes",
    "_claim_bound_check",
    "_standby_variant_refused",
    "_pool_epoch",
    "_pool_line_why",
    "_pool_refill",
    "_pool_refill_once",
    # lab 3 v198 (REVIEW-1266)
    "_pool_withdraw",
    "_pool_staged_app",
    "_member_view",
    "_visible_holders",
    "_device_trust_roots",
    "_warm_trust_digest",
    "_pool_cgroup_headroom_gb",
    "_claim_ui_deadline",
    "_pool_reclaim_path",
    "_pool_should_yield",
    "_proc_start_wall",
    "_pool_slot_why",
    "_pool_store_why",
    "_own_apps_missing",
    "_own_apps_kept",
    "_pool_wait_gone",
    "_room_why",
    "_free_standby",  # root 12-13: a solo up beside free standbys
    "_app_args_public",
    "_claim_arguments_refused",
    "_SecretRef",
    "busy_if_devices",
    "_machine_busy",
    "_same_up_in_line",
    "auto_slot",
}
CONSTS = {
    "QUEUE_MAX_S",
    "QUEUE_BARE_S",
    "STANDBY_BOOTING",
    "WARM_POOL_CLAIM_MINUTES",
    "CLAIM_LOOK_S",
    "STANDBY_COST_GB",
    "POOL_PSI_REFILL",
    "POOL_PSI_EXPIRE",
    "POOL_LOCK_WAIT_S",
    "WARM_PLAIN_ONLY",
    "WARM_DEFAULT_ONLY",
    "WARM_CLAIM_OK",
    "WARM_ENV_IGNORED",
    "WARM_ENV_TOO",
    "CLAIM_ARGUMENTS_MAX",
    "CLAIM_ARGUMENTS_BYTES",
    "DEVICE_RAM_GB",
    "RAM_RESERVE_GB",
    "POOL_REQUEST_TTL_S",
    "WARM_POOL_IDLE_MAX_MIN",
    "UP_MINUTES_MAX",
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
        "CU": CU,
        "CLI_FILE": str(HERE.parent / "frostline_core.py"),
        "subprocess": __import__("subprocess"),
        "math": __import__("math"),
        "shlex": __import__("shlex"),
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
        self.line: Record | None = None  # why a start waits in the box's line now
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
            SECRETS_DIR=self.agent / "secrets",
            DEVICE=self.device,
            CANON=self.canon,
            RECIPE=self.canon / "core.json",
            FC=SimpleNamespace(
                _etc=lambda name: None,
                team_box=lambda unreadable=True: box.team,
                protected_dir=lambda cfg, name: box.root / "protected" / name,
            ),
            CFG=None,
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
            capacity_check=lambda **_kw: {"admit": self.line},
            LAUNCH_LOCK=self.state / "LAUNCH.lock",
            ADMIT_ASK_S=0.05,
            PRESSURE_WAIT_S=60,
            R=self.root / "R",
            APPS=self.root / "apps",
            _boot_id=lambda: "boot-1",
            host_timezone=lambda: None,
            _device_trust_roots=lambda: None,
            _pool_cgroup_headroom_gb=lambda: None,
            GATED=False,
            H=SimpleNamespace(launch_settings=lambda app: {}),
            _capacity_why=lambda b, held: None,
            _resolve_caller_app=lambda a, name: str(self.app),
            _claim_localhost=lambda a, s: None,  # test_up_own_localhost's subject
            DEV=DEV,
            _devices_dir=lambda: DEVICES,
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
    date=None,
    status_bar_941=False,
    status_bar_time=None,
    reduce_motion=None,
    non_blinking_cursor=None,
    autocorrect=None,
    prediction=None,
    auto_allow_alerts=False,
    instant_navigation=False,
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
    app_logs=False,
    own_localhost=False,
    machine_localhost=False,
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
    "date": "2027-12-31",
    "status_bar_941": True,
    "status_bar_time": "09:41",
    "reduce_motion": "on",
    "non_blinking_cursor": "on",
    "autocorrect": "off",
    "prediction": "off",
    "auto_allow_alerts": True,
    "instant_navigation": True,
    "from_device": "b",
    "from_limit_mib": 5,
    "take_over_data": "x",
    "exec_host": True,
    "idle": "5m",
    "location": "1,2",
    "sigtrace": True,
    "app_logs": True,
    "own_localhost": True,
    "machine_localhost": True,
    "cpus": "2",
    "device_type": "iphone-17",
    "posture": "folded",
    "runtime": "ios-99.0-99Z99-arm64",
    "dev_overlay": "/tmp/provider-overlay",
    "fixture_route": ["route"],
    "project_origin": "http://project",
    "slots": 2,
    "deadline": 5,
    "xct": "x",
    "state": "0123456789ab:start",
    "paused": True,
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
        # frostline_core binds 42 names to the module's functions in one assignment: a list out of order calls the wrong one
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
        self.assertGreaterEqual(len(bound), 42)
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
            "--minutes 481 is longer than a claim serves (480)",
            self.ns["_warm_mismatch"](up_args(minutes=481), self.s),
        )
        self.assertIsNone(self.ns["_warm_mismatch"](up_args(time_scale=1), self.s))

    def test_a_long_session_takes_the_started_device(self) -> None:
        """the hint of an ended session says `up APP --minutes 240`: that is a claim, as long as the standby lives that long"""
        minutes = self.ns["pool_minutes"]
        self.assertEqual(
            [minutes(m) for m in (10, 9.2, 30, 960, 961, 1380)],
            [490, 490, 510, 1440, 1440, 1440],
        )
        for asked in (61, 240, 480):
            s = dict(self.s, t_up=time.time(), app_seconds=60 * minutes(10))
            self.assertIsNone(
                self.ns["_warm_mismatch"](up_args(minutes=asked), s), asked
            )
        s = dict(
            self.s, t_up=time.time(), app_seconds=60 * 70
        )  # booted by an older kit, or by hand with fewer minutes
        self.assertIn(
            "min left, the claim asks for 240",
            self.ns["_warm_mismatch"](up_args(minutes=240), s),
        )

    def test_the_apps_arguments_go_with_the_claim(self) -> None:
        secret = self.ns["_SecretRef"]
        for given, why in (
            (["-RCT_jsLocation", "127.1.2.3:8081", "", "ü=1"], None),
            (["-x"] * 52, None),
            (["-x", secret("token")], "--secret-arg"),
            (["two\nlines"], "line break"),
            (["a\tb"], "tab"),
            (["-x"] * 53, "that many"),
            (["ü" * 16385], "that many"),
        ):
            said = self.ns["_warm_mismatch"](up_args(app_arg=given), self.s)
            if why is None:
                self.assertIsNone(said, given)
            else:
                self.assertIn(why, said, given)

    def test_a_claim_and_its_standby_have_the_same_ios(self) -> None:
        other = "ios-99.0-99Z99-arm64"
        for runs, asked, why in (
            (None, None, None),
            (other, other, None),
            (None, other, "runs the default iOS, this launch asks for iOS 99.0"),
            (other, None, "runs iOS 99.0, this launch asks for the default iOS"),
            (other, "ios-98.0-98Z98-arm64", "asks for iOS 98.0"),
        ):
            s = dict(self.s, variant="device" + ("+runtime." + runs if runs else ""))
            got = self.ns["_warm_mismatch"](up_args(runtime=asked), s)
            if why is None:
                self.assertIsNone(got, (runs, asked))
            else:
                self.assertIn(why, got or "", (runs, asked))

    def test_a_claim_and_its_standby_are_the_same_device_type(self) -> None:
        for runs, asked, why in (
            (None, "iphone-17", None),  # the default type by its name
            (None, "iPhone 17", None),
            ("iphone-17", None, None),
            ("iphone-duo", "iphone-duo", None),
            (
                "iphone-duo",
                "iphone-duo-closed",
                "the standby is an iPhone Duo (open), this launch asks for an iPhone Duo (closed)",
            ),
            (
                None,
                "iphone-duo",
                "the standby is an iPhone 17, this launch asks for an iPhone Duo",
            ),
            (
                "iphone-duo",
                None,
                "the standby is an iPhone Duo (open), this launch asks for an iPhone 17",
            ),
            (None, "no-such-phone", "unknown device type"),
        ):
            s = dict(self.s, variant="device" + ("+devicetype." + runs if runs else ""))
            got = self.ns["_warm_mismatch"](up_args(device_type=asked), s)
            if why is None:
                self.assertIsNone(got, (runs, asked))
            else:
                self.assertIn(why, got or "", (runs, asked))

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
        # the core's own setting: nothing of the launch
        with unittest.mock.patch.dict(os.environ, {"FROSTLINE_SLEEP_IDLE": "3"}):
            self.assertIsNone(self.ns["_warm_mismatch"](up_args(), self.s))
        os.environ["FROSTLINE_ADMIT_RESERVE"] = (
            "4294967296"  # a team box's admission figure for this call (#2510), not a launch setting
        )
        try:
            self.assertIsNone(self.ns["_warm_mismatch"](up_args(), self.s))
        finally:
            del os.environ["FROSTLINE_ADMIT_RESERVE"]

    def test_a_switch_of_another_name_is_a_launch_setting_too(self) -> None:
        """a switch the runner takes and the command lets through starts another phone, whatever its name begins with: a
        standby started without it cannot serve the call, and one started with it cannot serve a call without"""
        kept = json.loads((HERE.parent / "verbs.json").read_text())["env_keep"]
        taken = json.loads((HERE.parents[1] / "runner" / "switches.json").read_text())
        names = [k for k in kept if k in taken and not k.startswith("FROSTLINE_")]
        self.assertIn("DARLING_NETPATH", names)
        for name in names:
            with unittest.mock.patch.dict(os.environ, {name: "0"}):
                why = self.ns["_warm_mismatch"](up_args(), self.s)
                started_with_it = self.box.standby(self.ns)
            self.assertIsNotNone(why, name)
            self.assertIn(name, why)
            self.assertIn(
                name, self.ns["_warm_mismatch"](up_args(), started_with_it) or ""
            )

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

    def test_an_argument_that_shows_a_secret_is_refused_and_the_spare_stays(
        self,
    ) -> None:
        self.box.standby(self.ns)
        with self.assertRaises(Fail) as cm:
            self.ns["_pool_up"](up_args(app_arg=["--url", "https://h/?token=1"]))
        self.assertEqual(cm.exception.kind, "usage")
        self.assertEqual((self.box.claims, self.box.stops), ([], []))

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

    def beside_an_up_that_waits(self, flow: SimpleNamespace) -> Record | None:
        """the launch FLOW comes while somebody's `up` waits for the standby to boot; -> what that `up` got"""
        s = self.box.standby(self.ns, state="launching")
        waits, booted = threading.Event(), threading.Event()
        got: list[Record | None] = []

        def wait(sb: Record, deadline: float) -> Record:
            self.assertEqual(threading.current_thread(), up, "the flow waited too")
            waits.set()
            self.assertTrue(booted.wait(20))
            self.box.put(dict(s, state="standby"))
            return self.box.read() or {}

        self.ns["_pool_wait_standby"] = wait
        up = threading.Thread(target=lambda: got.append(self.ns["_pool_up"](up_args())))
        up.start()
        self.assertTrue(waits.wait(20))
        try:
            self.assertIsNone(self.ns["_pool_up"](flow))
        finally:
            booted.set()
            up.join(20)
        return got[0]

    def test_a_flow_never_takes_the_standby_that_an_up_waits_for(self) -> None:
        """whether it could take the standby or would end it, it does neither, and the up gets the phone it waited for"""
        for options in ({}, {"appearance": "dark"}):  # the standby fits it; it does not
            with self.subTest(options=options):
                self.box.claims.clear()
                flow = up_args(target="Settings", **options)
                got = self.beside_an_up_that_waits(flow)
                self.assertIn("another up on this device waits", flow._warm["why"])
                self.assertEqual((self.box.stops, len(self.box.claims)), ([], 1))
                self.assertEqual((got or {}).get("warm", {}).get("path"), "warm")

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

    def test_a_standby_that_ended_with_the_claim_untaken_leaves_a_plain_start(
        self,
    ) -> None:
        # MEASURED 12-23: a standby that could not start took the person's up with it (exit 8)
        s = self.box.standby(self.ns)
        looks = []

        def ended(a: object) -> None:
            cur = self.box.read()
            assert cur is not None
            cur["state"] = "failed"
            cur["standby"]["claimed_at"] = 1.0
            self.box.put(cur)
            raise Fail("no-session", "the standby ended before it took this app: why")

        def alive(
            x: Record,
        ) -> bool:  # its supervisor clears the launch away for two more looks
            if self.box.claims or not looks and x["state"] != "failed":
                return True
            looks.append(x["id"])
            return len(looks) < 3

        ns = self.box.ns(
            supervisor_alive=alive,
            reap_leftovers=lambda x: self.box.spawned.append(x["id"]) or ([], []),
        )
        ns["_up_warm"] = ended
        a = up_args()
        self.assertIsNone(ns["_pool_up"](a))
        self.assertEqual(a._warm["path"], "plain")
        self.assertIn("ended before it took this app", a._warm["why"])
        # waited for until it was gone, and never stopped as a free one
        self.assertEqual((len(looks), self.box.spawned), (3, [s["id"]]))
        self.assertEqual(self.box.stops, [])
        self.assertIn("discard_s", a._warm)

    def test_a_standby_that_another_up_claimed_meanwhile_is_left_alone(self) -> None:
        self.box.standby(self.ns)

        def lost(a: object) -> None:
            cur = self.box.read()
            assert cur is not None
            cur["standby"]["claimed_at"], cur["state"] = 1.0, "launching"
            self.box.put(cur)
            raise Fail("no-session", "this device has no free standby")

        ns = self.box.ns(
            reap_leftovers=lambda x: self.box.spawned.append(x["id"]) or ([], [])
        )
        ns["_up_warm"] = lost
        t0 = time.monotonic()
        a = up_args()
        self.assertIsNone(ns["_pool_up"](a))
        self.assertLess(time.monotonic() - t0, 5)
        cur = self.box.read()
        assert cur is not None
        self.assertEqual(
            (cur["state"], self.box.stops, self.box.spawned), ("launching", [], [])
        )
        self.assertNotIn("discard_s", a._warm)

    def test_another_live_session_is_left_to_the_busy_check(self) -> None:
        self.box.put({"id": "app-1", "state": "ready", "app": {}})
        a = up_args()
        self.assertIsNone(self.ns["_pool_up"](a))
        self.assertEqual(self.box.stops, [])


class Refill(unittest.TestCase):
    def setUp(self) -> None:
        self.box = Box(self)
        self.ns = self.box.ns()
        self.session: Record = {"id": "app-1", "state": "ended"}

    def request(self, size: int = 1, idle: float = 10.0, **over: object) -> Record:
        """the Go core's stop tail as the refill reads it (adapters/hostfacts requestRefill, stophost_test.go): the down's begin,
        then the request with the pool's one decision in it (hostfacts poolConfig)"""
        go_down_begin(self.ns, self.box.state)
        token = f"{int(time.time() * 1000):x}-{os.urandom(4).hex()}"
        req = {
            "token": token,
            "app": str(self.box.app),
            "kit": self.ns["_warm_kit_id"](),
            "t": time.time(),
            "after_session": self.session["id"],
            "boot_id": "boot-1",
            "pool": {
                "size": size,
                "idle_min": idle,
                "from": "/etc/frostline/pool/warm-pool",
            },
        }
        req.update(over)
        (self.box.state / "pool-refill.json").write_text(json.dumps(req))
        return {"requested": token}

    def test_a_standing_request_is_refilled(self) -> None:
        out = self.request()
        self.assertIsNone(self.ns["_pool_refill_decision"](out["requested"])[0])

    def test_the_standby_is_the_phone_before_it_again(self) -> None:
        other = "ios-99.0-99Z99-arm64"
        booted: list[SimpleNamespace] = []

        class Parser:
            def parse_args(self, argv: list[str]) -> SimpleNamespace:
                return SimpleNamespace(argv=argv)

        ns = self.box.ns(
            parser=lambda: Parser(),
            launch_up=lambda a: booted.append(a) or {"ok": True, "session": "sb-2"},
        )
        same: list[tuple[str, Record, list[str]]] = [
            ("device+runtime." + other, {"runtime": other}, ["--runtime", other]),
            ("device", {}, []),
            (
                "device+devicetype.iphone-duo+runtime." + other,
                {"runtime": other, "device_type": "iphone-duo"},
                ["--runtime", other, "--device-type", "iphone-duo"],
            ),
        ]
        for variant, named, words in same:
            self.box.put(dict(self.session, variant=variant), alive=False)
            out = self.request(**named)
            res = ns["_pool_refill"](SimpleNamespace(token=out["requested"]))
            self.assertTrue(res["refilled"], res)
            argv = booted.pop().argv
            self.assertEqual(argv[argv.index("--standby-idle") + 2 :], words)
        # a request that names another iOS or type than its session ran boots nothing: the file is the account's own
        differs: list[tuple[str, Record, str]] = [
            ("device", {"runtime": other}, "another iOS"),
            ("device+runtime." + other, {}, "another iOS"),
            ("device", {"device_type": "iphone-duo"}, "another device type"),
            ("device+devicetype.iphone-duo", {}, "another device type"),
        ]
        for variant, named, why in differs:
            self.box.put(dict(self.session, variant=variant), alive=False)
            out = self.request(**named)
            res = ns["_pool_refill"](SimpleNamespace(token=out["requested"]))
            self.assertEqual((res["refilled"], booted), (False, []))
            self.assertIn(why, res["why"])

    def test_the_refill_takes_the_cores_decision_and_reads_no_policy_of_its_own(
        self,
    ) -> None:
        # one decider (root 12-13): the Go stop tail decides the pool at the down and hands it over in the request; a request
        # without that decision boots nothing, whatever this step's environment or the box's file says
        os.environ["FROSTLINE_WARM_POOL"] = "4"
        self.addCleanup(os.environ.pop, "FROSTLINE_WARM_POOL", None)
        for pool in (
            None,
            {"size": 0, "idle_min": 10.0},
            {"size": "2", "idle_min": 10.0},
            {"size": 1},
        ):
            out = self.request(pool=pool)
            self.assertIn(
                "no pool decision",
                self.ns["_pool_refill_decision"](out["requested"])[0],
                pool,
            )
        self.box.put(
            {"id": "sb-9", "state": "standby", "t_up": 1, "standby": {"idle_s": 1}},
            device="a-2",
        )
        out = self.request(size=1)
        self.assertIn(
            "pool is full (1 of 1)",
            self.ns["_pool_refill_decision"](out["requested"])[0],
        )

    def test_a_pool_decision_is_checked_on_read_and_a_bad_one_boots_nothing(
        self,
    ) -> None:
        # root 12-13 F3: the request is a file of the account's own state; the refill checks the decision in it, never trusts it
        good = {"size": 2, "idle_min": 10.0, "from": "/etc/frostline/pool/warm-pool"}
        bad = {
            "no from": (
                {k: v for k, v in good.items() if k != "from"},
                "no pool decision",
            ),
            "an unknown key": (dict(good, extra=1), "no pool decision"),
            "a list": ([good], "no pool decision"),
            "size a bool": (dict(good, size=True), "pool size True"),
            "size a float": (dict(good, size=2.0), "pool size 2.0"),
            "size a string": (dict(good, size="2"), "pool size '2'"),
            "size 0": (dict(good, size=0), "pool size 0 is not 1..16"),
            "size above the devices": (
                dict(good, size=17),
                "pool size 17 is not 1..16",
            ),
            "idle an int": (dict(good, idle_min=10), "idle_min 10 "),
            "idle a bool": (dict(good, idle_min=True), "idle_min True"),
            "idle 0": (dict(good, idle_min=0.0), "idle_min 0.0"),
            "idle negative": (dict(good, idle_min=-1.0), "idle_min -1.0"),
            "idle too long": (
                dict(good, idle_min=1380.5),
                "idle_min 1380.5 is not a number in (0, 1380]",
            ),
            "idle infinite": (dict(good, idle_min=float("inf")), "idle_min inf"),
            "idle nan": (dict(good, idle_min=float("nan")), "idle_min nan"),
            "from a number": (dict(good, **{"from": 1}), "from is not a string"),
        }
        booted: list[object] = []
        ns = self.box.ns(
            parser=None, launch_up=lambda a: booted.append(a) or {"ok": True}
        )
        for name, (pool, why) in bad.items():
            out = self.request(pool=pool)
            res = ns["_pool_refill"](SimpleNamespace(token=out["requested"]))
            self.assertEqual((res["refilled"], booted), (False, []), name)
            self.assertIn(
                why, res["why"], name
            )  # the refill's record says why (the device's pool-refill.log)
            self.assertFalse(
                (self.box.state / "pool-refill.json").exists(), name
            )  # and its request is withdrawn
        out = self.request(pool=dict(good, idle_min=1380.0))
        self.assertIsNone(self.ns["_pool_refill_decision"](out["requested"])[0])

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

    def test_a_later_up_or_down_withdraws_the_request(self) -> None:
        out = self.request()
        go_down_begin(self.ns, self.box.state)  # down racing the refill
        self.assertIn(
            "withdrawn", self.ns["_pool_refill_decision"](out["requested"])[0]
        )
        out = self.request()
        self.ns["_pool_up"](up_args())  # an up first
        self.assertIn(
            "withdrawn", self.ns["_pool_refill_decision"](out["requested"])[0]
        )
        old = self.request()
        new = self.request()
        self.assertIn("newer", self.ns["_pool_refill_decision"](old["requested"])[0])
        self.assertIsNone(self.ns["_pool_refill_decision"](new["requested"])[0])

    def test_refill_boots_a_standby_with_the_pool_settings_or_withdraws_its_request(
        self,
    ) -> None:
        out = self.request(idle=5.0)
        self.box.put(dict(self.session, variant="device+ownlocalhost"), alive=False)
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
        self.assertEqual(  # the core's idle minutes, 5 + the 480 a claim may ask for
            (argv[argv.index("--minutes") + 1], argv[argv.index("--standby-idle") + 1]),
            ("485", "5.0"),
        )
        self.assertEqual(booted[0]._pool["token"], out["requested"])
        # whose localhost it has: test_up_own_localhost
        self.assertEqual(booted[0]._was["variant"], "device+ownlocalhost")
        self.assertFalse((self.box.state / "pool-refill.json").exists())
        out = self.request()
        self.box.mem = (False, {"why": "memory: low"})
        res = ns["_pool_refill"](SimpleNamespace(token=out["requested"]))
        self.assertEqual((res["refilled"], res["why"]), (False, "memory: low"))
        self.assertFalse(
            (self.box.state / "pool-refill.json").exists()
        )  # a skip withdraws its own request

    def test_the_request_stands_until_the_standby_is_recorded(self) -> None:
        # canary-lite script-paths (12-13): a refill that dropped its request before its up was invisible to `down --all`, whose
        # AllBegin waits only on devices with a request; the standby then outlived the down --all
        req = self.box.state / "pool-refill.json"

        class Parser:
            def parse_args(self, argv: list[str]) -> SimpleNamespace:
                return SimpleNamespace(argv=argv)

        seen = []

        def up(_a: SimpleNamespace) -> dict[str, object]:
            seen.append(req.exists())
            return {"ok": True, "session": "sb-2"}

        def fails(_a: SimpleNamespace) -> dict[str, object]:
            seen.append(req.exists())
            raise OSError("the up failed")

        for launch in (up, fails):
            out = self.request()
            ns = self.box.ns(parser=lambda: Parser(), launch_up=launch)
            with contextlib.suppress(OSError):
                ns["_pool_refill"](SimpleNamespace(token=out["requested"]))
            self.assertFalse(req.exists(), launch.__name__)
        self.assertEqual(seen, [True, True])

    def refill_in_line(self, ns: Record, token: str) -> tuple[threading.Thread, Record]:
        """a refill that stands in the box's line (it has asked once), in a thread of its own; its answer comes in the dict"""
        self.box.line = {"reason": "cpu", "why": "over the knee"}
        out: Record = {}
        asked, check = threading.Event(), ns["capacity_check"]

        def ask(**kw: object) -> Record | None:
            asked.set()
            return check(**kw)

        ns["capacity_check"] = ask
        t = threading.Thread(
            target=lambda: out.update(ns["_pool_refill"](SimpleNamespace(token=token)))
        )
        t.start()
        self.addCleanup(t.join, 10)
        self.assertTrue(asked.wait(30), out)
        return t, out

    def free(self, name: str) -> bool:
        """the device's lock NAME is free within a second, as an up or a down that waits for it finds it"""
        fd = self.ns["_pool_lock"](self.box.state / name, 1.0)
        if fd is not None:
            os.close(fd)
        return fd is not None

    def test_a_standby_in_line_holds_no_lock_and_an_up_ends_it(self) -> None:
        # 12-23: the refill after a down held the device's locks while it stood in the box's line; the person's next up on the device
        # was refused after 60 s ("another `up` or `down` on it is in progress")
        ns = self.box.ns(parser=None, launch_up=lambda _a: self.fail("it started"))
        t, out = self.refill_in_line(ns, self.request()["requested"])
        for _ in range(5):
            self.assertTrue(self.free("pool.lock") and self.free("LAUNCH.lock"))
            time.sleep(0.03)
        t0 = time.monotonic()
        self.ns["_pool_up"](up_args())
        self.assertLess(time.monotonic() - t0, 2.0)
        self.box.line = None  # room now, and the request is gone: nothing starts on the person's device
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertIs(out["refilled"], False)
        # the last thing it waited for: the box, or this test's own look at the lock
        self.assertIn(
            out["waited_for"], ("over the knee", "an up or down holds this device")
        )
        self.assertIn("withdrawn", out["why"])

    def test_a_standby_in_line_asks_again_after_somebody_who_only_looked(self) -> None:
        # a down that names another session holds the device's lock for an instant and withdraws nothing
        booted: list[SimpleNamespace] = []

        class Parser:
            def parse_args(self, argv: list[str]) -> SimpleNamespace:
                return SimpleNamespace(argv=argv)

        def up(a: SimpleNamespace) -> Record:
            booted.append(a)
            return {"ok": True, "session": "sb-3"}

        ns = self.box.ns(parser=lambda: Parser(), launch_up=up)
        t, out = self.refill_in_line(ns, self.request()["requested"])
        fd = self.ns["_pool_lock"](self.box.state / "pool.lock", 5.0)
        self.assertIsNotNone(fd)
        time.sleep(0.3)  # some asks long
        self.assertTrue(t.is_alive(), out)
        self.box.line = None
        os.close(fd)
        t.join(5)
        self.assertEqual((out["refilled"], out["session"]), (True, "sb-3"))
        self.assertEqual(out["waited_for"], "an up or down holds this device")

    def test_a_standby_that_got_its_place_starts_and_asks_no_more(self) -> None:
        booted: list[SimpleNamespace] = []

        class Parser:
            def parse_args(self, argv: list[str]) -> SimpleNamespace:
                return SimpleNamespace(argv=argv)

        def up(a: SimpleNamespace) -> Record:
            booted.append(a)
            self.assertFalse(self.free("pool.lock"))  # one decision and its start: held
            return {"ok": True, "session": "sb-2"}

        ns = self.box.ns(parser=lambda: Parser(), launch_up=up)
        t, out = self.refill_in_line(ns, self.request()["requested"])
        time.sleep(0.2)
        self.assertEqual(booted, [])
        self.box.line = None
        t.join(5)
        self.assertEqual((out["refilled"], out["session"]), (True, "sb-2"))
        self.assertIs(booted[0]._admitted, True)
        self.assertGreater(booted[0]._pool["in_line_s"], 0.1)

    def test_the_line_ends_with_the_request_and_with_the_pressures_minute(self) -> None:
        ns = self.box.ns(parser=None, launch_up=None)
        self.box.line = {"reason": "pressure", "why": "psi"}
        self.assertEqual(
            [ns["_pool_line_why"](s) for s in (0.0, 59.0, 60.0)], ["psi", "psi", None]
        )
        self.box.line = {"reason": "cpu", "why": "over the knee"}
        self.assertEqual(ns["_pool_line_why"](90.0), "over the knee")
        fd = os.open(self.box.state / "LAUNCH.lock", os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        # `up --device auto` took the device and stands in line itself
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.box.line = None
        self.assertIn("another launch", ns["_pool_line_why"](5.0))
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.box.line = {"reason": "cpu", "why": "over the knee"}
        ns = self.box.ns(parser=None, launch_up=None)
        ns["POOL_REQUEST_TTL_S"] = 0.3
        out = ns["_pool_refill"](SimpleNamespace(token=self.request()["requested"]))
        self.assertIn("too old", out["why"])
        self.assertEqual(out["waited_for"], "over the knee")
        self.assertFalse((self.box.state / "pool-refill.json").exists())

    def test_no_room_at_all_ends_the_refill_and_its_request(self) -> None:
        def full(**_kw: object) -> Record:
            raise Fail("full", "the box is full")

        ns = self.box.ns(parser=None, launch_up=None, capacity_check=full)
        with self.assertRaises(Fail):
            ns["_pool_refill"](SimpleNamespace(token=self.request()["requested"]))
        self.assertFalse((self.box.state / "pool-refill.json").exists())
        self.assertTrue(self.free("pool.lock"))

    def test_device_in_use_pool_full_memory_kit(self) -> None:
        out = self.request()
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
        tok = self.request(size=2)["requested"]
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

    def test_no_standby_where_the_phone_before_it_left_no_list_of_ios_apps(
        self,
    ) -> None:
        # a standby starts from the kept LaunchServices store and never makes one: it ended with exit 8 at every refill
        tok = self.request()["requested"]
        run = self.box.root / "R" / "launch" / "r" / "20261223T100000Z-abcd"
        run.mkdir(parents=True)
        self.box.put(
            {"id": "app-1", "state": "ended", "app_run": str(run)}, alive=False
        )
        ask = lambda: self.ns["_pool_refill_decision"](tok)[0]  # noqa: E731
        self.assertIsNone(ask())  # a phone that says nothing of a store
        named = "0123" * 6  # as run.py names a store
        result = run / "result.json"
        result.write_text(
            json.dumps(
                {
                    "lsd_system_store": {
                        "source": "seed",
                        "key": named,
                        "kept": "not kept: saved app data was restored",
                    }
                }
            )
        )
        self.assertIn("not kept here yet", ask())
        kept = self.box.root / "protected" / "lsd-store" / named
        (self.box.root / "protected" / "lsd-store" / ("f" * 24)).mkdir(parents=True)
        (
            self.box.root / "protected" / "lsd-store" / ("f" * 24) / "complete.json"
        ).write_text("{}")
        self.assertIn("not kept here yet", ask())  # another iOS's store
        kept.mkdir()
        self.assertIn("not kept here yet", ask())  # one that is being saved
        (kept / "complete.json").write_text("{}")
        self.assertIsNone(ask())
        for bad in ("../../etc", ["x"], None, 7):  # a guest can write the record
            result.write_text(json.dumps({"lsd_system_store": {"key": bad}}))
            self.assertIsNone(ask(), bad)
        result.write_text(json.dumps({"lsd_system_store": "x"}))
        self.assertIsNone(ask())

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
