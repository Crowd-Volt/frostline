"""lab 3 v194: the warm-pool claim and the supervisor's
standby phase, run on a fake session. A second claim and an incompatible claim are refused and leave the standby as it was; a claim
whose control folder is missing (F1) or whose request cannot be written leaves the standby free; a device with no state folder is
`no-session` (F2); the standby variant token is refused outside `up --standby` (F3); a claimed session's periodic save sees the
claimed app's store (F4); an unclaimed standby expires under the claim lock and the runner is told through CONTROL (F5); a `down`
(stop file) of an unclaimed standby ends the standby phase without a claim."""

from __future__ import annotations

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
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(
    0, str(HERE.parent)
)  # frostline_watch for the supervisor's standby phase

from warm_pool_fixture import load  # noqa: E402

Record = dict[str, Any]

NAMES = {
    "_warm_pool_args",
    "_standby_refusal",
    "_standby_lock",
    "_start_it",
    "_standby_variant_refused",
    "_standby_idle_s",
    "_standby_expire",
    "_supervise_standby",
    "_up_warm",
    "control_dir",
    "control_write",
    "_PeriodicSave",
    "_app_data_period",
    "_standby_rules_key",
    "_process_age_s",
    "_warm_given",
    "_claim_bound_check",
    "_session_bound_end",
    "pool_minutes",
    "_pool_wait_standby",
}
CONSTS = {
    "STANDBY_REFUSED",
    "STANDBY_IDLE_DEFAULT_MIN",
    "WARM_DEFAULT_ONLY",
    "WARM_PLAIN_ONLY",
    "WARM_POOL_CLAIM_MINUTES",
    "UP_MINUTES_MAX",
    "CLAIM_LOOK_S",
    "STANDBY_BOOTING",
}


class Fail(Exception):
    def __init__(self, kind: str, message: str, **extra: object) -> None:
        super().__init__(message)
        self.kind, self.extra = kind, extra


def _load(**fakes: object) -> Record:
    ns: Record = {
        "os": os,
        "re": re,
        "json": json,
        "time": time,
        "hashlib": __import__("hashlib"),
        "fcntl": fcntl,
        "Path": Path,
        "sys": sys,
        "Fail": Fail,
        "subprocess": __import__("subprocess"),
        "APP_DATA_PERIOD_S": 300.0,
    }
    ns.update(fakes)
    return load(HERE.parent / "frostline_core.py", NAMES, CONSTS, ns)


PROF = {"services": None, "bridge": None, "tcc": None, "scale": 3, "metal": False}
RUN_NAME = "20261122T170000Z-abcd"


class Box:
    """a fake device: STATE, R/control/<run>, one session record"""

    def __init__(
        self,
        test: unittest.TestCase,
        state: str = "standby",
        claimed: bool = False,
        make_control: bool = True,
    ) -> None:
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        old = os.umask(0o022)
        test.addCleanup(os.umask, old)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.r = self.root / "r"
        self.run = self.r / "launch/r" / RUN_NAME
        self.run.mkdir(parents=True)
        self.ctl = self.r / "control" / RUN_NAME
        if make_control:
            self.ctl.mkdir(parents=True, mode=0o700)
            os.chmod(self.ctl, 0o700)
        app = self.root / "IceCubes.app"
        app.mkdir()
        (app / "Info.plist").write_bytes(b"x")
        self.app = app
        sb = {"profile_app": "/x/Preferences.app"}
        if claimed:
            sb["claimed_at"] = 1.0
        self.session: Record = {
            "id": "agent-1",
            "state": state,
            "standby": sb,
            "t_up": time.time() - 10,
            "app_seconds": 600,
            "run": str(self.root / "sessrun"),
            "app": {"dir": str(self.root / "prof"), "app_name": "Preferences.app"},
        }
        self.writes = []
        self.decisions = {}
        self.decided = []
        self.metal_rule: Record | None = None
        self.controller_done, self.stopped = None, []

    def ns(self, **over: object) -> Record:
        box = self

        def write_session(
            s: Record,
            fields: tuple[str, ...] | None = None,
            expect: Record | None = None,
        ) -> bool:
            if any(box.session.get(k) != v for k, v in (expect or {}).items()):
                return False
            box.writes.append((s.get("state"), dict(s.get("standby") or {})))
            box.session = json.loads(json.dumps(s))
            return True

        def stage_app(app: object) -> object:
            return (
                str(box.root / "staged"),
                "sha",
                {
                    "bundle_id": "com.example.ice",
                    "app_name": "IceCubes.app",
                    "executable": "IceCubes",
                    "embedded_js_bundle": False,
                    "entries": [],
                },
            )

        def decisions(
            L: object,
            d: Path,
            app_path: Path,
            recipe: Record,
            metal: Record | None = None,
        ) -> Record:
            box.metal_rule = metal
            box.decided.append("app" if "staged" in str(d) else "prof")
            return dict(
                box.decisions.get("app" if "staged" in str(d) else "prof", PROF)
            )

        fakes: Record = dict(
            STATE=self.state,
            R=self.r,
            SECRETS_DIR=self.r / "secrets",
            DEVICE=None,
            CANON=self.root,
            RELAUNCH_MIN_REMAINING_S=120,
            DEFAULT_UP_TIMEOUT=5,
            read_session=lambda: json.loads(json.dumps(box.session)),
            write_session=write_session,
            supervisor_alive=lambda s: True,
            phases=lambda run: {},
            own_app_run=lambda s: box.run,
            _resolve_caller_app=lambda a, name: str(box.app),
            _checked_member_app_path=lambda a, p: p,
            stage_app=stage_app,
            metal_refused=lambda d, variant, target: None,
            _launch_module=lambda: None,
            _standby_decisions=decisions,
            _webgl_saved=lambda bid: "",
            app_data_store=lambda bid, variant="": box.root / "appdata/dev" / bid,
            app_data_holder=lambda *x: None,
            app_data_device=lambda: "dev",
            app_data_clear=lambda *x, **k: {},
            _clear_keychain=lambda a: False,
            H=SimpleNamespace(
                app_info=lambda app: {"display": "Ice Cubes"},
                list_apps=lambda cfg: [],
                resolve_app=None,
            ),
            CFG=None,
            launch_controller_done=lambda run: box.controller_done,
            stop_run=lambda s, proc: box.stopped.append(s.get("id")),
            _pool_memory=lambda adding=0.0: (True, {}),
            _pool_should_yield=lambda s: False,
            _claimed_localhost=lambda a, app: None,  # test_up_own_localhost
            _app_for_device=lambda app, kind, typed, tree: (
                None
            ),  # test_device_sizes_tools
        )  # v198
        (self.root / "core.json").write_text("{}")
        (self.root / "runner").mkdir(exist_ok=True)
        (self.root / "runner/launch.py").write_text("# rules v1\n")
        fakes.update(over)
        return _load(**fakes)


def warm_args(**kw: object) -> SimpleNamespace:
    base: Record = dict(
        standby=False,
        target="IceCubes",
        app=None,
        variant=None,
        dev=False,
        clear_state=False,
        app_arg=[],
        metro=False,
        ephemeral=False,
        timeout=2,
        force=False,
    )
    base.update(kw)
    return SimpleNamespace(**base)


class Claim(unittest.TestCase):
    def test_second_claim_is_refused_and_changes_nothing(self) -> None:
        for state, claimed in (
            ("launching", True),
            ("standby", True),
            ("ready", False),
        ):
            box = Box(self, state=state, claimed=claimed)
            ns = box.ns()
            with self.assertRaises(Fail) as e:
                ns["_up_warm"](warm_args())
            self.assertEqual(e.exception.kind, "no-session")
            self.assertEqual(box.writes, [])
            self.assertFalse((box.ctl / "frostline-claim.req").exists())

    def test_incompatible_claim_is_refused_and_the_standby_stays_free(self) -> None:
        box = Box(self)
        box.decisions["app"] = dict(PROF, metal=True)
        ns = box.ns()
        with self.assertRaises(Fail) as e:
            ns["_up_warm"](warm_args())
        self.assertEqual(e.exception.kind, "unsupported")
        self.assertIn("Metal", str(e.exception))
        self.assertEqual((box.writes, box.session["state"]), ([], "standby"))

    def test_a_resting_ipad_takes_no_app_that_a_new_one_would_refuse(self) -> None:
        box, asked = Box(self), []

        def refuses(*of: object, **more: object) -> None:
            asked.append((of, more))
            raise Fail("unsupported", "MyApp.app is made for iPhone only")

        with self.assertRaisesRegex(Fail, "for iPhone only"):
            box.ns(_app_for_device=refuses)["_up_warm"](
                warm_args(device_type="ipad-a16", _typed_argv=["MyApp"])
            )
        self.assertEqual((box.writes, box.session["state"]), ([], "standby"))
        self.assertEqual(asked[0][0], (str(box.app), "ipad-a16", ["MyApp"]))
        self.assertEqual(list(asked[0][1]), ["tree"])  # the build that starts

    def test_f1_missing_control_folder_does_not_burn_the_standby(self) -> None:
        box = Box(self, make_control=False)
        ns = box.ns()
        with self.assertRaises(Fail) as e:
            ns["_up_warm"](warm_args())
        self.assertEqual(e.exception.kind, "no-session")
        self.assertEqual(box.writes, [])  # never flipped to launching
        self.assertNotIn("claimed_at", box.session["standby"])

    def test_a_claim_asks_the_metal_rule_once(self) -> None:
        """Each answer starts two programs and looks at the shader compiler; the refusal has asked already."""
        box, rule = Box(self), {"need": True, "on": True}
        self.claim_ready(box, metal_refused=lambda d, variant, target: rule)
        self.assertEqual(box.decided[-1], "app")
        self.assertEqual(box.metal_rule, rule)

    def test_the_decisions_go_by_a_metal_answer_that_is_there(self) -> None:
        import frostline_warm_pool as pool

        asked: list[str] = []

        def rule(app_dir: str, recipe: Record) -> Record:
            asked.append(app_dir)
            return {"need": False}

        launcher: Any = SimpleNamespace(
            app_services_need=lambda d: False,
            app_links_webkit=lambda d, *names: False,
            app_tcc_prompt_need=lambda *a: False,
            screen_scale_auto=lambda app: (3, ""),
            sdl2_canvas_env=lambda app: None,
            flutter_metal_auto=rule,
        )
        core: Any = None
        got = pool._standby_decisions(
            core, launcher, "/d", "/d/X.app", {}, {"need": True}
        )
        self.assertEqual((got["metal"], asked), (True, []))
        got = pool._standby_decisions(core, launcher, "/d", "/d/X.app", {})
        self.assertEqual((got["metal"], asked), (False, ["/d"]))

    def test_a_claim_says_whose_localhost_the_app_has_before_it_is_asked_for(
        self,
    ) -> None:
        box, said = Box(self), []

        def note(a: object, app: str) -> None:
            said.append((app, box.session["state"]))

        self.claim_ready(box, _claimed_localhost=note)
        self.assertEqual(said, [(str(box.app), "standby")])
        box = Box(self)
        box.decisions["app"] = dict(PROF, metal=True)
        with self.assertRaises(Fail):  # a plain launch follows, and says it
            box.ns(_claimed_localhost=note)["_up_warm"](warm_args())
        self.assertEqual(len(said), 1)

    def test_a_claim_looks_again_once_nobody_else_can_take_the_standby(self) -> None:
        """An `up` can wait for a standby that still starts, and what it needs can change meanwhile: the account's file, say."""
        box, looks = Box(self), []

        def differs(a: object, s: Record) -> str:
            with (
                self.assertRaises(BlockingIOError),
                open(box.state / "standby-claim.lock") as other,
            ):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            looks.append(s["id"])
            return "the standby has a localhost of its own"

        a = warm_args(_pool_expect=box.session["id"])
        with self.assertRaisesRegex(Fail, "a localhost of its own") as e:
            box.ns(_warm_mismatch=differs)["_up_warm"](a)
        self.assertEqual(e.exception.kind, "unsupported")
        self.assertEqual((looks, box.writes), ([box.session["id"]], []))
        self.assertFalse((box.ctl / "frostline-claim.req").exists())

    def test_f1_a_request_that_cannot_be_written_resets_the_session(self) -> None:
        box = Box(self)

        def broken(fd: int, name: str, body: Record) -> None:
            raise OSError("disk full")

        ns = box.ns()
        ns["control_write"] = broken
        with self.assertRaises(OSError):
            ns["_up_warm"](warm_args(_launch="ab" * 16))
        self.assertEqual(box.writes[0][0], "launching")
        self.assertEqual(box.session["state"], "standby")
        self.assertNotIn("claimed_at", box.session["standby"])
        self.assertIsNone(box.session.get("launch"))  # nor the claim's token (#2089)
        self.assertIsNone(
            box.session.get("app_data")
        )  # the hold on the claimed app's data store goes with it

    def tree(self, events: list[str]) -> Record:
        """fake show/hide: what the standby's tree is shown now, and the order of record writes and shows"""
        shown: set[tuple[str, str]] = set()

        def show(s: Record, entries: list[tuple[str, str]]) -> list[tuple[str, str]]:
            events.append("show")
            new = [x for x in entries if x not in shown]
            shown.update(entries)
            return new

        def hide(s: Record, entries: list[tuple[str, str]]) -> None:
            events.append("hide")
            shown.difference_update(entries)

        return {
            "shown": shown,
            "claim_shown": lambda d, store: [
                ("apps", "staged"),
                ("appdata", "dev/com.example.ice"),
                ("appdata", "dev/.com.example.ice.lock"),
            ],
            "show_to_tree": show,
            "hide_from_tree": hide,
        }

    def test_a_claim_shows_the_tree_its_app_and_store_only_after_the_record_is_its_own(
        self,
    ) -> None:
        box, events = Box(self), []
        fakes = self.tree(events)
        shown = fakes.pop("shown")
        ns = box.ns(**fakes)
        write = ns["write_session"]

        def write_logged(
            s: Record,
            fields: tuple[str, ...] | None = None,
            expect: Record | None = None,
        ) -> bool:
            events.append("write")
            return write(s, fields=fields, expect=expect)

        ns["write_session"] = write_logged
        real_write = ns["control_write"]

        def write_then_ready(fd: int, name: str, body: Record) -> None:
            events.append("request")
            real_write(fd, name, body)
            box.session.update(state="ready", ready_at=time.time(), ui=True)

        ns["control_write"] = write_then_ready
        self.assertTrue(ns["_up_warm"](warm_args())["ok"])
        self.assertEqual(events[:3], ["write", "show", "request"])
        self.assertEqual(len(shown), 3)

    def test_a_claim_by_another_app_takes_the_first_apps_data_off_the_tree(
        self,
    ) -> None:
        """before the request: no program of the claimed app has run then. A claim that fails later finds the phone without it, and puts it back"""
        first = [("appdata", "dev/com.first"), ("appdata", "dev/.com.first.lock")]
        for own, left in (([], 5), (first, 3)):
            box, events = Box(self), []
            fakes = self.tree(events)
            shown = fakes.pop("shown")
            shown.update(first)
            asked: list[list[tuple[str, str]]] = []

            def of_its_app(
                s: Record,
                entries: list[tuple[str, str]],
                own: list[tuple[str, str]] = own,
                asked: list[list[tuple[str, str]]] = asked,
            ) -> list[tuple[str, str]]:
                self.assertEqual(s["state"], "standby")  # the record before the claim
                asked.append(entries)
                return own

            ns = box.ns(**fakes, shown_for_its_app=of_its_app)
            real_write = ns["control_write"]

            def write_then_ready(
                fd: int,
                name: str,
                body: Record,
                real: Callable[..., None] = real_write,
                box: Box = box,
                events: list[str] = events,
            ) -> None:
                events.append("request")
                real(fd, name, body)
                box.session.update(state="ready", ready_at=time.time(), ui=True)

            ns["control_write"] = write_then_ready
            self.assertTrue(ns["_up_warm"](warm_args())["ok"])
            self.assertEqual(
                events, ["hide", "show", "request"] if own else ["show", "request"]
            )
            self.assertEqual((len(shown), len(asked[0])), (left, 3))

    def test_a_standby_no_longer_free_is_shown_nothing(self) -> None:
        box, events = Box(self), []
        fakes = self.tree(events)
        shown = fakes.pop("shown")
        ns = box.ns(**fakes)
        # taken meanwhile
        ns["write_session"] = lambda s, fields=None, expect=None: False
        with self.assertRaises(Fail) as e:
            ns["_up_warm"](warm_args())
        self.assertEqual(e.exception.kind, "no-session")
        self.assertEqual(shown, set())
        self.assertNotIn("show", events)

    def test_a_request_that_cannot_be_written_leaves_nothing_shown(self) -> None:
        box, events = Box(self), []
        fakes = self.tree(events)
        shown = fakes.pop("shown")
        ns = box.ns(**fakes)

        def broken(fd: int, name: str, body: Record) -> None:
            raise OSError("disk full")

        ns["control_write"] = broken
        with self.assertRaises(OSError):
            ns["_up_warm"](warm_args())
        self.assertEqual(shown, set())
        self.assertEqual(events, ["show", "hide"])
        # and takes nothing that the phone started with
        shown.add(("apps", "staged"))
        with self.assertRaises(OSError):
            ns["_up_warm"](warm_args())
        self.assertEqual(shown, {("apps", "staged")})
        self.assertEqual(box.session["state"], "standby")

    def test_claim_writes_one_request_and_flips_once(self) -> None:
        box = Box(self)
        ns = box.ns()
        real_write = ns["control_write"]

        def write_then_ready(fd: int, name: str, body: Record) -> None:
            real_write(fd, name, body)
            box.session.update(state="ready", ready_at=time.time(), ui=True)

        ns["control_write"] = write_then_ready
        out = ns["_up_warm"](warm_args(_launch="ab" * 16))
        self.assertTrue(out["ok"])
        self.assertEqual(  # the standby's record is the claim's run: it carries the agent claim's token (#2089)
            (box.session["id"], box.session["launch"]), (out["session"], "ab" * 16)
        )
        body = json.loads((box.ctl / "frostline-claim.req").read_text())
        self.assertEqual(
            (body["receipt_sha256"], body["app_data_store"]),
            ("sha", str(box.root / "appdata/dev/com.example.ice")),
        )
        self.assertEqual([w[0] for w in box.writes], ["launching"])
        with self.assertRaises(Fail):  # and the standby is gone
            box.session.update(state="launching")
            ns["_up_warm"](warm_args())

    def claim_ready(self, box: Box, **fakes: object) -> tuple[Record, Record]:
        ns = box.ns(**fakes)
        real_write = ns["control_write"]

        def write_then_ready(fd: int, name: str, body: Record) -> None:
            real_write(fd, name, body)
            box.session.update(state="ready", ready_at=time.time(), ui=True)

        ns["control_write"] = write_then_ready
        return ns, ns["_up_warm"](warm_args())

    def test_claim_reply_counts_its_boot_marks_from_the_claim_not_the_standby(
        self,
    ) -> None:
        box = Box(self)
        ns = box.ns()
        real_write = ns["control_write"]
        up = box.session["t_up"]  # the standby came up 10 s ago

        def write_then_ready(fd: int, name: str, body: Record) -> None:
            real_write(fd, name, body)
            now = time.time()
            box.session.update(
                state="ready",
                ready_at=now,
                ui=True,
                boot={  # as boot_breakdown writes it: seconds after the standby's up
                    "t0": "frostline up",
                    "launch_start": 1.5,
                    "app_proc": 2.0,
                    "first_frame": round(now - up + 0.5, 2),
                    "milestones": {
                        "main-runloop": 2.5,
                        "scene-connect": round(now - up + 0.25, 2),
                    },
                },
            )

        ns["control_write"] = write_then_ready
        out = ns["_up_warm"](warm_args())
        self.assertTrue(out["ok"])
        boot = out["boot"]
        self.assertLess(boot["first_frame"], 5.0)  # the claim's, not the standby's age
        self.assertGreaterEqual(boot["first_frame"], 0.4)
        self.assertEqual(boot["first_frame"], out["claim"]["first_frame_s"])
        self.assertTrue(boot["t0"].startswith("the claim's own start"))
        self.assertIsNone(boot["launch_start"])  # happened at the standby's boot
        self.assertIsNone(boot["app_proc"])
        self.assertIsNone(boot["milestones"]["main-runloop"])
        self.assertLess(boot["milestones"]["scene-connect"], 5.0)
        self.assertIsInstance(out["up_s"], float)
        self.assertLess(out["up_s"], 5.0)
        self.assertIsNone(
            out["phases"]
        )  # no prepare/boot/install phases happened in a claim; the key is there, null
        self.assertEqual(box.session["t_up"], up)  # the standby's own up time is kept

    def test_up_s_counts_the_wait_for_a_booting_standby(self) -> None:
        # perf-blitz-01 12-14 (lab 5): an up 0.3 s after a down waited 4.3 s for the refill's standby to boot, then
        # claimed in 3.2 s; up_s said 3.2 while the caller waited 7.7. up_s counts from the up's own start, as a
        # plain up's does; the claim's part stays in claim.ready_s.
        box = Box(self)
        ns = box.ns()
        real_write = ns["control_write"]

        def write_then_ready(fd: int, name: str, body: Record) -> None:
            real_write(fd, name, body)
            box.session.update(state="ready", ready_at=time.time(), ui=True)

        ns["control_write"] = write_then_ready
        out = ns["_up_warm"](warm_args(timeout=60, _t_begin=time.time() - 4.0))
        self.assertTrue(out["ok"])
        self.assertGreaterEqual(out["up_s"], 4.0)
        self.assertLess(out["claim"]["ready_s"], 4.0)

    def test_a_standby_is_refused_to_an_app_that_asked_for_webgl(self) -> None:
        box = Box(self)
        ns = box.ns()
        asked: list[str] = []
        ns["_webgl_saved"] = lambda bid: asked.append(bid) or "set"
        with self.assertRaisesRegex(Fail, "starts with WebGL"):
            ns["_up_warm"](warm_args())
        self.assertEqual(len(asked), 1)
        self.assertEqual(box.writes, [], "the standby is not claimed")

    def test_a_standby_serves_an_app_set_off_webgl(self) -> None:
        box = Box(self)
        ns = box.ns()
        ns["_webgl_saved"] = lambda bid: "off"
        real_write = ns["control_write"]

        def write_then_ready(fd: int, name: str, body: Record) -> None:
            real_write(fd, name, body)
            box.session.update(state="ready", ready_at=time.time(), ui=True)

        ns["control_write"] = write_then_ready
        ns["_up_warm"](warm_args())
        self.assertTrue(box.writes, "the standby is claimed")

    def test_v196_kept_profile_decisions_and_the_same_app_skip_both_rule_runs(
        self,
    ) -> None:
        box = Box(self)
        ns = box.ns()
        box.session["app"].update(
            receipt_sha256="sha"
        )  # the standby's profile app is the claimed staged app
        box.session["standby"]["profile_decisions"] = {
            "rules": ns["_standby_rules_key"](),
            "receipt_sha256": "sha",
            "decisions": PROF,
        }
        _ns, out = self.claim_ready(box)
        self.assertTrue(out["ok"])
        self.assertEqual(box.decided, [], "neither launch.py rule run is repeated")
        self.assertEqual(box.session["standby"]["app_needs"], PROF)
        cli = out["claim"]["cli_s"]
        self.assertEqual(list(cli)[-1], "request_published")
        self.assertLessEqual(cli["app_staged"], cli["request_published"])

    def test_v196_stale_kept_decisions_are_worked_out_again(self) -> None:
        for change in (
            {"rules": "old rules"},
            {"receipt_sha256": "another profile build"},
        ):
            box = Box(self)
            ns = box.ns()
            box.session["app"].update(receipt_sha256="sha")
            kept = {
                "rules": ns["_standby_rules_key"](),
                "receipt_sha256": "sha",
                "decisions": dict(PROF, metal=True),
            }
            box.session["standby"]["profile_decisions"] = dict(kept, **change)
            _ns, out = self.claim_ready(box)
            self.assertTrue(out["ok"], change)
            self.assertEqual(box.decided, ["prof"], change)
            self.assertEqual(box.session["standby"]["decisions"], PROF)

    def test_v196_another_app_gets_its_own_decisions(self) -> None:
        box = Box(self)
        ns = box.ns()
        box.session["app"].update(receipt_sha256="profile build")
        box.session["standby"]["profile_decisions"] = {
            "rules": ns["_standby_rules_key"](),
            "receipt_sha256": "profile build",
            "decisions": PROF,
        }
        box.decisions["app"] = dict(PROF, metal=True)
        with self.assertRaises(Fail) as e:
            box.ns()["_up_warm"](warm_args())
        self.assertEqual(e.exception.kind, "unsupported")
        self.assertEqual(box.decided, ["app"])

    def test_a_claim_whose_app_fails_is_a_clean_launch_failed(self) -> None:
        box = Box(self)
        ns = box.ns()
        real_write = ns["control_write"]

        def write_then_fail(fd: int, name: str, body: Record) -> None:
            real_write(fd, name, body)
            os.rename(box.ctl / name, box.ctl / "frostline-claim.taken")
            box.session.update(state="failed", runner_error="the app exited")

        ns["control_write"] = write_then_fail
        with self.assertRaises(Fail) as e:
            ns["_up_warm"](warm_args())
        self.assertEqual(e.exception.kind, "launch-failed")
        self.assertIn("the app exited", str(e.exception))

    def test_a_standby_that_ended_before_it_took_the_claim_says_so(self) -> None:
        # its request still lies there, so nothing of the app ran: _pool_up starts it plain. One that took it, one that somebody
        # stopped and one that is only slow stay this up's own answer
        for name, ended, kind in (
            ("failed", {"state": "failed", "runner_error": "no store"}, "no-session"),
            ("ended", {"state": "ended", "reason": "bound"}, "no-session"),
            ("dead", {"dead": True}, "no-session"),
            ("taken", {"state": "failed", "taken": True}, "launch-failed"),
            ("gone", {"state": "failed", "gone": True}, "launch-failed"),
            ("stopped", {"state": "ended", "stop_by": {"pid": 1}}, "launch-failed"),
            ("slow", {}, "timeout"),
        ):
            with self.subTest(name):
                box = Box(self)
                alive = [True]
                ns = box.ns(
                    supervisor_alive=lambda s, alive=alive: alive[0],
                    stop_by_brief=lambda by: by,
                )
                real_write = ns["control_write"]

                def write(
                    fd: int,
                    name: str,
                    body: Record,
                    box: Box = box,
                    how: Record = ended,
                    alive: list[bool] = alive,
                    real: Any = real_write,  # noqa: ANN401 - the CLI's own function
                ) -> None:
                    real(fd, name, body)
                    if how.get("taken"):
                        os.rename(box.ctl / name, box.ctl / "frostline-claim.taken")
                    if how.get("gone"):
                        os.rename(box.ctl, box.root / "aside")
                    alive[0] = not how.get("dead")
                    box.session.update(
                        {
                            k: v
                            for k, v in how.items()
                            if k not in ("taken", "gone", "dead")
                        }
                    )

                ns["control_write"] = write
                with self.assertRaises(Fail) as e:
                    ns["_up_warm"](warm_args(timeout=0.3))
                self.assertEqual(e.exception.kind, kind)
                if name == "failed":
                    self.assertIn("no store", str(e.exception))

    def test_a_claim_that_frostlines_own_check_ended_names_the_check(self) -> None:
        # the runner's own last line is only "completed": what ended the app is the check
        box = Box(self)
        ns = box.ns()
        real_write = ns["control_write"]

        def write_then_end(fd: int, name: str, body: Record) -> None:
            real_write(fd, name, body)
            box.session.update(
                state="ready",
                ui=False,
                runner_error="the launch worker ended",
                own_check="a file differs",
                reason_ui="app exited before first UI: Frostline ended it: a file differs: runner: "
                + "its long last line " * 30,
            )

        ns["control_write"] = write_then_end
        with self.assertRaises(Fail) as e:
            ns["_up_warm"](warm_args())
        self.assertIn("Frostline ended it: a file differs", str(e.exception))
        self.assertEqual(e.exception.extra["why"], "own-check")
        self.assertEqual(e.exception.extra["own_check"], "a file differs")
        step: Any = e.exception.extra["next"]
        self.assertEqual(
            step.said(None),
            {
                "next": "frostline down",
                "hint": "then give the same command again; if it ends so again, doctor looks at the files",
                "or": ["frostline doctor"],
            },
        )

    def test_a_claimed_app_that_hears_no_touch_is_a_failed_start(self) -> None:
        box = Box(self)
        ns = box.ns()
        real_write = ns["control_write"]

        def write_then_deaf(fd: int, name: str, body: Record) -> None:
            real_write(fd, name, body)
            box.session.update(
                state="ready", ui=False, touch_refused=True, reason_ui="hears no touch"
            )

        ns["control_write"] = write_then_deaf
        with self.assertRaises(Fail) as e:
            ns["_up_warm"](warm_args())
        self.assertIn("hears no touch", str(e.exception))
        self.assertEqual(e.exception.extra["why"], "no-touch")
        step: Any = e.exception.extra["next"]
        self.assertEqual(step.said(None)["next"], "frostline relaunch")

    def test_a_standby_whose_launch_ended_is_refused_at_once(self) -> None:
        # a request to a runner that has exited would be answered only by the timeout
        box = Box(self)
        box.controller_done = {"exit": 3}
        with self.assertRaises(Fail) as e:
            box.ns()["_up_warm"](warm_args())
        self.assertEqual(e.exception.kind, "no-session")
        self.assertFalse((box.ctl / "frostline-claim.req").exists())
        self.assertEqual((box.writes, box.session["state"]), ([], "standby"))

    def test_f2_no_device_state_is_no_session(self) -> None:
        box = Box(self)
        ns = box.ns(STATE=box.root / "no-such-device")
        with self.assertRaises(Fail) as e:
            ns["_up_warm"](warm_args())
        self.assertEqual(e.exception.kind, "no-session")


class ClaimPublication(unittest.TestCase):
    def test_interrupted_after_publication_keeps_the_committed_claim(self) -> None:
        for taken in (False, True):
            box = Box(self)
            ns = box.ns()
            publish = ns["control_write"]

            def interrupt(
                fd: int,
                name: str,
                body: Record,
                write: Callable[[int, str, Record], None] = publish,
                take: bool = taken,
                ctl: Path = box.ctl,
            ) -> None:
                write(fd, name, body)
                if take:
                    os.rename(ctl / name, ctl / "frostline-claim.taken")
                raise KeyboardInterrupt

            ns["control_write"] = interrupt
            with self.assertRaises(KeyboardInterrupt):
                ns["_up_warm"](warm_args())
            self.assertEqual(box.session["state"], "launching")
            self.assertTrue(
                box.session["app_data"]["store"].endswith("com.example.ice")
            )

    def test_withdrawn_control_path_after_publication_keeps_the_claim(self) -> None:
        box = Box(self)
        ns = box.ns()
        publish = ns["control_write"]

        def interrupt(fd: int, name: str, body: Record) -> None:
            publish(fd, name, body)
            os.rename(box.ctl / name, box.ctl / "frostline-claim.taken")
            box.ctl.rename(box.ctl.with_name("withdrawn"))
            raise KeyboardInterrupt

        ns["control_write"] = interrupt
        with self.assertRaises(KeyboardInterrupt):
            ns["_up_warm"](warm_args())
        self.assertEqual(box.session["state"], "launching")

    def test_a_rollback_never_writes_over_a_launch_the_supervisor_ended(self) -> None:
        # interrupted before publication: the rollback reads `launching`, the supervisor then ends the device; the
        # rollback must not merge state=standby over that `ended`
        box = Box(self)
        ns = box.ns()

        def interrupt(fd: int, name: str, body: Record) -> None:
            raise KeyboardInterrupt

        read = ns["read_session"]

        def read_then_supervisor_ends() -> Record:
            cur = read()
            if (
                box.session.get("state") == "launching"
                and not (box.ctl / "frostline-claim.req").exists()
            ):
                box.session["state"] = "ended"
            return cur

        ns["control_write"] = interrupt
        ns["read_session"] = read_then_supervisor_ends
        with self.assertRaises(KeyboardInterrupt):
            ns["_up_warm"](warm_args())
        self.assertEqual(box.session["state"], "ended")


class Options(unittest.TestCase):
    def test_f3_standby_token_only_through_up_standby(self) -> None:
        ns = _load()
        for v in ("standby", "device+standby", "standby+device"):
            with self.assertRaises(Fail) as e:
                ns["_standby_variant_refused"](
                    SimpleNamespace(standby=False, variant=v)
                )
            self.assertEqual(e.exception.kind, "usage")
        ns["_standby_variant_refused"](
            SimpleNamespace(standby=False, variant="device+standbyx")
        )
        ns["_standby_variant_refused"](SimpleNamespace(standby=True, variant="standby"))
        ns["_standby_variant_refused"](SimpleNamespace(variant=None))

    def test_f5_idle_minutes(self) -> None:
        ns = _load()
        self.assertEqual(ns["_standby_idle_s"](None), 1800)
        self.assertEqual(ns["_standby_idle_s"]("0"), 0)
        self.assertEqual(ns["_standby_idle_s"]("1.5"), 90)
        for bad in ("-1", "x", "nan"):
            with self.assertRaises(Fail):
                ns["_standby_idle_s"](bad)
        a = SimpleNamespace(
            standby=False, standby_idle="5", target="x", app=None, variant=None
        )
        with self.assertRaises(
            Fail
        ):  # lab 3 v197: refused for every plain up, before any launch work
            ns["_standby_variant_refused"](a)
        a = SimpleNamespace(
            standby=True,
            standby_idle="5",
            target=None,
            app=None,
            variant=None,
            dev=False,
            clear_state=False,
            app_arg=[],
            metro=False,
            ephemeral=False,
        )
        ns["_warm_pool_args"](a)
        self.assertEqual(a.standby_idle_s, 300)

    def test_f4_claimed_session_saves_periodically(self) -> None:
        ns = _load()
        before = {"prefix": "/p", "app_data": None}
        after = {
            "prefix": "/p",
            "app_data": {"store": "/s/appdata/dev/com.example.ice"},
        }
        self.assertFalse(ns["_PeriodicSave"](before, Path("/tmp")).on)
        self.assertTrue(ns["_PeriodicSave"](after, Path("/tmp")).on)


class FakeProc:
    def __init__(self, ends_when: Callable[[], bool] | None = None) -> None:
        self.ends_when = ends_when

    def poll(self) -> int | None:
        return 0 if self.ends_when is not None and self.ends_when() else None


class SupervisorPhase(unittest.TestCase):
    def setUp(self) -> None:
        self.box = Box(self)
        self.updates = []

    def update(self, **kw: object) -> None:
        self.updates.append(kw)
        self.box.session.update(kw)

    def test_ready_then_claim_taken(self) -> None:
        box = self.box
        (box.ctl / "standby.ready").write_text(json.dumps({"processes": 7}))
        (box.ctl / "frostline-claim.taken").write_text("{}")
        ns = box.ns()
        stop = box.root / "stop"
        self.assertTrue(
            ns["_supervise_standby"](dict(box.session), FakeProc(), stop, self.update)
        )

    def test_ready_sets_standby_and_down_ends_it_unclaimed(self) -> None:
        box = self.box
        (box.ctl / "standby.ready").write_text(json.dumps({"processes": 7}))
        stop = box.root / "stop"
        ns = box.ns()
        calls = {"n": 0}

        def proc_poll() -> bool:  # `down` writes the stop file once the standby is up
            calls["n"] += 1
            if box.session.get("state") == "standby":
                stop.write_text("down")
            return False

        self.assertFalse(
            ns["_supervise_standby"](
                dict(box.session), FakeProc(proc_poll), stop, self.update
            )
        )
        self.assertEqual(box.session["state"], "standby")
        self.assertFalse((box.ctl / "standby.expire").exists())

    def test_f5_idle_expiry_marks_ending_and_tells_the_runner(self) -> None:
        box = self.box
        box.session["standby"]["idle_s"] = 0.2
        (box.ctl / "standby.ready").write_text("{}")
        ns = box.ns()
        stop = box.root / "stop"
        t0 = time.time()

        def runner_ends() -> (
            bool
        ):  # the runner ends on the marker; run.sh does not (its monitor waits for the session bound)
            if (box.ctl / "standby.expire").exists():
                box.controller_done = {"exit": 0}
            return False

        out = ns["_supervise_standby"](
            dict(box.session), FakeProc(runner_ends), stop, self.update
        )
        self.assertFalse(out)
        self.assertLess(time.time() - t0, 5)
        self.assertEqual(
            (box.session["state"], box.session["reason"]),
            ("stopping", "standby idle expiry"),
        )
        self.assertEqual(
            json.loads((box.ctl / "standby.expire").read_text())["why"], "idle expiry"
        )
        self.assertEqual(box.stopped, ["agent-1"])  # stopped now, as down stops it

    def test_f5_expiry_stops_the_run_when_the_marker_cannot_be_written(self) -> None:
        box = self.box
        box.session["standby"]["idle_s"] = 0.2
        (box.ctl / "standby.ready").write_text("{}")
        ns = box.ns()

        def broken(fd: int, name: str, body: Record) -> None:
            raise OSError(5, "control write fails")

        ns["control_write"] = broken
        self.assertFalse(
            ns["_supervise_standby"](
                dict(box.session), FakeProc(), box.root / "stop", self.update
            )
        )
        self.assertFalse((box.ctl / "standby.expire").exists())
        self.assertEqual(box.stopped, ["agent-1"])  # no marker, the run still stopped

    def test_a_launch_that_ends_before_a_claim_is_stopped_now(self) -> None:
        box = self.box
        box.controller_done = {"exit": 3}
        ns = box.ns()
        self.assertFalse(
            ns["_supervise_standby"](
                dict(box.session), FakeProc(), box.root / "stop", self.update
            )
        )
        self.assertEqual(
            box.session["reason"], "the standby launch ended before it was ready"
        )
        self.assertEqual(box.stopped, ["agent-1"])

    def test_f5_expiry_never_ends_a_claimed_standby(self) -> None:
        box = self.box
        box.session["standby"]["claimed_at"] = time.time()
        box.session["state"] = "launching"
        ns = box.ns()
        self.assertFalse(ns["_standby_expire"](dict(box.session), box.run, self.update))
        self.assertFalse((box.ctl / "standby.expire").exists())
        self.assertEqual(self.updates, [])


class ClaimWhileBooting(unittest.TestCase):
    """perf-blitz-01 fix b: a claim is published while the standby still boots (state launching, its runner's control folder
    made), so the runner can start the claimed app as a plain generation 1 instead of pre-starting an empty one to bind"""

    def ready_after_publication(self, ns: Record, box: Box) -> None:
        publish = ns["control_write"]

        def write_then_ready(fd: int, name: str, body: Record) -> None:
            publish(fd, name, body)
            box.session.update(state="ready", ready_at=time.time(), ui=True)

        ns["control_write"] = write_then_ready

    def test_a_launching_standby_is_claimed_once(self) -> None:
        box = Box(self, state="launching")
        ns = box.ns()
        self.ready_after_publication(ns, box)
        out = ns["_up_warm"](warm_args())
        self.assertTrue(out["ok"])
        self.assertEqual([w[0] for w in box.writes], ["launching"])
        self.assertIn("claimed_at", box.writes[0][1])
        body = json.loads((box.ctl / "frostline-claim.req").read_text())
        self.assertEqual(body["receipt_sha256"], "sha")
        self.assertEqual(
            box.session["app"]["signature"],
            hashlib.sha256(b"").hexdigest(),  # its receipt names no file
        )
        with self.assertRaises(Fail):  # one claim only
            box.session.update(state="launching")
            ns["_up_warm"](warm_args())

    def test_a_flip_between_the_read_and_the_write_is_claimed_once_more(self) -> None:
        # the supervisor writes state standby (runner's standby.ready) after the claim read the launching record
        box = Box(self, state="launching")
        ns = box.ns()
        self.ready_after_publication(ns, box)
        write = ns["write_session"]
        flipped = []

        def flip_first(s: Record, fields: object = None, expect: object = None) -> bool:
            if not flipped:
                flipped.append(1)
                box.session.update(state="standby")
                box.session["standby"]["ready_at"] = 1.0
            return write(s, fields, expect)

        ns["write_session"] = flip_first
        self.assertTrue(ns["_up_warm"](warm_args())["ok"])
        self.assertEqual(len(box.writes), 1)
        state, sb = box.writes[0]
        self.assertEqual((state, sb["ready_at"]), ("launching", 1.0))
        self.assertIn("claimed_at", sb)

    def test_pool_wait_returns_once_the_runner_has_its_control_folder(self) -> None:
        for has_control in (True, False):
            box = Box(self, state="launching", make_control=has_control)
            ns = box.ns()
            t0 = time.monotonic()
            got = ns["_pool_wait_standby"](box.session, time.monotonic() + 0.5)
            self.assertEqual(got["state"], "launching")
            self.assertEqual(time.monotonic() - t0 < 0.4, has_control)

    def test_pool_wait_sees_the_control_folder_between_two_looks_at_the_record(
        self,
    ) -> None:
        box = Box(self, state="launching")
        box.ctl.rename(box.root / "later")
        now, looks = [0.0], []

        def sleep(seconds: float) -> None:
            now[0] += seconds
            if now[0] >= 0.03 and not box.ctl.exists():
                (box.root / "later").rename(box.ctl)

        def read() -> Record:
            looks.append(now[0])
            return dict(box.session)

        clock = SimpleNamespace(monotonic=lambda: now[0], sleep=sleep, time=time.time)
        got = box.ns(time=clock, read_session=read)["_pool_wait_standby"](
            box.session, 20.0
        )
        self.assertEqual(got["state"], "launching")
        # the record is read anew before the claim, and not at every look at the folder
        self.assertEqual(len(looks), 2)
        self.assertLess(looks[1], 0.05)

    def test_an_expiry_buffered_over_a_core_restart_refuses_the_claim(self) -> None:
        # the supervisor's expiry wrote CONTROL/standby.expire, but its record write is still queued (core down):
        # the record reads free; the claim must fail before publication (then the pool launches plain)
        box = Box(self)
        (box.ctl / "standby.expire").write_text("{}")
        with self.assertRaises(Fail) as e:
            box.ns()["_up_warm"](warm_args())
        self.assertEqual(e.exception.kind, "no-session")
        self.assertIn("ending", str(e.exception))
        self.assertEqual(box.writes, [])
        self.assertFalse((box.ctl / "frostline-claim.req").exists())

    def test_the_flip_waits_out_a_claim_and_follows_its_rollback(self) -> None:
        # a claim on the launching record (no flip over it); its publication is then rolled back: the standby still flips
        box = Box(self, state="launching")
        box.session["standby"]["claimed_at"] = time.time()
        (box.ctl / "standby.ready").write_text("{}")
        stop = box.root / "stop"
        states: list[str] = []

        def update(expect: Record | None = None, **kw: object) -> bool:
            if any(box.session.get(k) != v for k, v in (expect or {}).items()):
                return False
            box.session.update(json.loads(json.dumps(kw)))
            return True

        def memory(adding: float = 0.0) -> tuple[bool, Record]:
            states.append(box.session["state"])
            if len(states) == 1:  # the rollback, then something wakes the supervisor
                box.session["standby"].pop("claimed_at")
                threading.Timer(0.1, (box.ctl / "wake").touch).start()
            elif box.session["state"] == "standby":
                stop.write_text("down")
            return True, {}

        ns = box.ns(_pool_memory=memory)
        self.assertFalse(
            ns["_supervise_standby"](dict(box.session), FakeProc(), stop, update)
        )
        self.assertEqual(states, ["launching", "standby"])

    def test_a_claim_published_before_ready_ends_at_its_own_bound(self) -> None:
        # a claim the booting runner never took ends at the claim's --minutes, not at the standby's longer bound
        box = Box(self, state="launching")
        box.session["standby"].update(claimed_at=1.0, claim_bound_end=time.time() - 1)
        updates: list[Record] = []

        def update(expect: Record | None = None, **kw: object) -> bool:
            updates.append(kw)
            box.session.update(kw)
            return True

        stop = box.root / "stop"
        t0 = time.time()
        self.assertFalse(
            box.ns()["_supervise_standby"](dict(box.session), FakeProc(), stop, update)
        )
        self.assertLess(time.time() - t0, 2)
        self.assertIn({"reason": "session bound (claimed standby)"}, updates)
        self.assertTrue(stop.exists())

    def test_core_restart_mid_refill_then_claim_keeps_the_claim(self) -> None:
        # flakes-8 (12-14) fold-in: the core restarts while a refill boots; the runner writes standby.ready, the supervisor's
        # flip to standby is queued (SS buffer), the core comes back, `up` claims the launching record, then the queued
        # flip replays. The replay must not write over the claim (state standby, the claim's fields gone), and the
        # supervisor's standby phase must end on the taken claim, so the claimed launch runs to ready or to a fast failure.
        box = Box(self, state="launching")
        (box.ctl / "standby.ready").write_text(json.dumps({"processes": 7}))
        core = {"up": False}
        queued: list[tuple[Record, Record | None]] = []
        held = json.loads(json.dumps(box.session))

        def store_merge(kw: Record, expect: Record | None) -> bool:
            if any(box.session.get(k) != v for k, v in (expect or {}).items()):
                return False
            box.session.update(json.loads(json.dumps(kw)))
            return True

        def flush() -> None:
            while core["up"] and queued:
                store_merge(*queued.pop(0))

        def sup_read() -> (
            Record
        ):  # frostline_sessions.read: flush, then the store; the held copy while the core is down
            flush()
            return json.loads(json.dumps(box.session if core["up"] else held))

        def sup_update(expect: Record | None = None, **kw: object) -> bool:
            if not core["up"]:
                queued.append((kw, expect))
                return True
            flush()
            return store_merge(kw, expect)

        cli = box.ns()
        claimed: list[Record] = []

        def memory(adding: float = 0.0) -> tuple[bool, Record]:
            if (
                queued and not claimed
            ):  # the core is back; the supervisor's buffer is still unsent
                core["up"] = True
                claimed.append(cli["_up_warm"](warm_args(no_wait=True)))
                take = threading.Timer(  # the runner takes it (fix b: before its pre-start)
                    0.2,
                    os.rename,
                    (
                        box.ctl / "frostline-claim.req",
                        box.ctl / "frostline-claim.taken",
                    ),
                )
                take.start()
                self.addCleanup(take.join)
            return True, {}

        sup = box.ns(read_session=sup_read, _pool_memory=memory)
        t0 = time.time()
        got = sup["_supervise_standby"](
            dict(box.session), FakeProc(), box.root / "stop", sup_update
        )
        self.assertTrue(got, "the standby phase ends on the taken claim")
        self.assertLess(time.time() - t0, 5)
        self.assertEqual(claimed[0]["state"], "launching")
        self.assertEqual(queued, [], "the queued flip was sent")
        sb = box.session["standby"]
        self.assertEqual(box.session["state"], "launching")
        self.assertTrue(sb.get("claimed_at") and sb.get("claim_bound_end"))
        self.assertNotIn("ready_at", sb, "the replayed flip was refused")
        self.assertEqual(box.session["app"]["bundle_id"], "com.example.ice")


if __name__ == "__main__":
    unittest.main()
