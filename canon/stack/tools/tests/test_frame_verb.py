"""frame-step lane: `frostline frame freeze|step [N]|resume|status` against a stand-in
runner that speaks run.py FrameStep's interactive protocol (status frozen, CONTROL/frostline-frame-step-<id>.cmd taken by rename,
.step-<seq>.json answers, the take's final reply). CONTROL is the host-owned R/control/<run>/ (root ruling 2026-11-22), never the
device-writable run folder. The protocol names are checked against run.py so the two cannot drift.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_frame_verb"""

import fcntl
import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any, TypedDict, Unpack
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-frame-verb-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_frame as FRAME  # noqa: E402

RUN_PY = (HERE.parents[2] / "runtime/demoapp-launch/run.py").read_text()
STEP = 16666667
RUN_NAME = "20261122T220000Z-f5e1"


class FakeFreezeOptions(TypedDict, total=False):
    refuse: str
    drop: set[int]
    png_dir: Path
    unsaved: set[int]
    no_log: bool
    per_frame_s: float


class FakeFreeze(threading.Thread):
    """run.py's side: take the request, freeze (or refuse), answer step and resume commands, end with the take's reply"""

    def __init__(
        self,
        run: Path,
        refuse: str | None = None,
        drop: tuple[int, ...] | set[int] = (),
        png_dir: Path | None = None,
        unsaved: tuple[int, ...] | set[int] = (),
        no_log: bool = False,
        per_frame_s: float = 0.0,
    ) -> None:
        super().__init__(daemon=True)
        self.ctl, self.refuse, self.drop, self.stop = run, refuse, set(drop), False
        self.request: dict[str, Any] = {}
        self.k, self.commands = 0, []
        self.unsaved, self.no_log, self.per_frame_s = set(unsaved), no_log, per_frame_s

    def _write(self, name: str, doc: dict[str, Any]) -> None:
        tmp = self.ctl / ("." + name + ".tmp")
        tmp.write_text(json.dumps(doc))
        os.replace(tmp, self.ctl / name)

    def run(self) -> None:
        while not self.stop and not list(self.ctl.glob("frostline-time-scale-*.req")):
            time.sleep(0.003)
        if self.stop:
            return
        req = next(self.ctl.glob("frostline-time-scale-*.req"))
        body = json.loads(req.read_text())
        req.unlink()
        self.request, rid = body, body["id"]
        if self.refuse:
            self._write(
                f"frostline-time-scale-{rid}.json",
                {"ok": False, "code": self.refuse, "error": f"refused: {self.refuse}"},
            )
            return
        out = self.ctl / (f"frame-step-{rid}")
        out.mkdir()
        self._write(
            f"frostline-frame-step-{rid}.status",
            {
                "id": rid,
                "state": "frozen",
                "step": -1,
                "interactive": True,
                "b0_ns": 10**12,
            },
        )
        cmd = self.ctl / (f"frostline-frame-step-{rid}.cmd")
        while not self.stop:
            try:
                os.rename(cmd, cmd.with_suffix(".cmd-taken"))
            except OSError:
                time.sleep(0.003)
                continue
            c = json.loads(cmd.with_suffix(".cmd-taken").read_text())
            cmd.with_suffix(".cmd-taken").unlink()
            self.commands.append(c)
            if c["op"] == "resume":
                self._write(
                    "frostline-frame-step-{}.step-{}.json".format(rid, c["seq"]),
                    {"ok": True, "seq": c["seq"], "index": self.k - 1},
                )
                self._write(
                    f"frostline-frame-step-{rid}.status",
                    {"id": rid, "state": "done", "ok": True, "interactive": True},
                )
                self._write(
                    f"frostline-time-scale-{rid}.json",
                    {
                        "ok": True,
                        "id": rid,
                        "interactive": True,
                        "resumed": True,
                        "steps": self.k,
                        "missed": len(self.drop & set(range(self.k))),
                        "frame_exact": not self.drop,
                        "released": 4,
                        "n_after": 1,
                        "wall_s": 1.5,
                    },
                )
                return
            frames = []
            for _ in range(c["n"]):
                k, self.k = self.k, self.k + 1
                whole = k not in self.drop
                f = {
                    "index": k,
                    "b_ns": 10**12 + k * STEP,
                    "outcome": 1 if whole else 5,
                    "presented": whole,
                    "changed": whole and k > 0,
                    "wall_ms": 40.0,
                }
                if whole and c.get("save", True) and k not in self.unsaved:
                    (out / (f"f{k:05d}.png")).write_bytes(b"\x89PNG%d" % k)
                    f["saved"] = (
                        True  # review of #1284 (finding 8): the runner says which frames it saved
                    )
                f["exact"] = whole
                frames.append(f)
                if not self.no_log:
                    with open(
                        self.ctl / (f"frostline-frame-step-{rid}.jsonl"), "a"
                    ) as log:
                        log.write(
                            json.dumps(
                                {"k": k, "b_ns": f["b_ns"], "outcome": f["outcome"]}
                            )
                            + "\n"
                        )
                time.sleep(self.per_frame_s)
            dropped = [f["index"] for f in frames if not f["presented"]]
            self._write(
                "frostline-frame-step-{}.step-{}.json".format(rid, c["seq"]),
                {
                    "ok": True,
                    "seq": c["seq"],
                    "op": "step",
                    "index": self.k - 1,
                    "changed": any(f["changed"] for f in frames),
                    "expected": c["n"],
                    "presented": c["n"] - len(dropped),
                    "exact": c["n"] - len(dropped),
                    "dropped": dropped,
                    "inexact": dropped,
                    "frame_exact": not dropped,
                    "wall_s": 0.04 * c["n"],
                    "frames": frames,
                },
            )


class FrameBase(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(scratch_dir(self.addCleanup, prefix="fl-frame-verb-run-"))
        # root ruling 2026-11-22: frame control lives in the host-owned control folder R/control/<run>/, never in the run folder
        self.app_run, self.ctl, self.frames = (
            self.t / "demoapp-launch/r" / RUN_NAME,
            self.t / "control" / RUN_NAME,
            self.t / "frames",
        )
        self.app_run.mkdir(parents=True)
        self.ctl.mkdir(parents=True)
        self.ctl.chmod(0o700)
        self.frames.mkdir()
        (self.frames / "display.step").write_bytes(b"\0" * 4096)
        # review of #1284 (finding 2): the runner holds an exclusive lock on its device's time page for its life
        page = self.t / "protected/time-pages" / (RUN_NAME + ".page")
        page.parent.mkdir(parents=True)
        page.write_bytes(b"\0" * 4096)
        self.page_lock = os.open(page, os.O_RDONLY)
        fcntl.flock(self.page_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.addCleanup(self.runner_dies)
        patch = mock.patch.object(F, "R", self.t)
        patch.start()
        self.addCleanup(patch.stop)
        self.session = {
            "state": "ready",
            "id": "fv1",
            "run": str(self.t / "cli"),
            "app_run": str(self.app_run),
            "frames": str(self.frames),
        }

    def runner_dies(self) -> None:
        if self.page_lock is not None:
            os.close(self.page_lock)
            self.page_lock = None

    def frame(self, *argv: str | int | Path) -> dict[str, Any]:
        a = F.parser().parse_args(["frame"] + [str(x) for x in argv])
        with mock.patch.object(F, "read_session", return_value=self.session):
            return FRAME.frame(F, a)

    def runner(self, **kw: Unpack[FakeFreezeOptions]) -> FakeFreeze:
        r = FakeFreeze(self.ctl, **kw)
        r.start()
        self.addCleanup(setattr, r, "stop", True)
        return r


class FrameVerb(FrameBase):
    def test_freeze_step_step_n_resume(self) -> None:
        r = self.runner()
        fz = self.frame("freeze", "--idle-timeout", "120")
        self.assertTrue(fz["frozen"])
        self.assertEqual((fz["index"], fz["hz"]), (-1, 60))
        self.assertEqual(
            r.request["frame_step"],
            {"interactive": True, "hz": 60, "idle_timeout_s": 120, "save": "none"},
        )
        self.assertEqual(self.frame("status")["frozen"], True)
        one = self.frame("step")
        self.assertEqual(
            (
                one["index"],
                one["changed"],
                one["expected"],
                one["presented"],
                one["frame_exact"],
            ),
            (0, False, 1, 1, True),
        )
        out = self.t / "sheet"
        many = self.frame("step", 5, "--out", out)
        self.assertEqual(
            (many["index"], many["changed"], many["presented"]), (5, True, 5)
        )
        self.assertEqual(many["wall_ms_per_frame"], 40.0)
        self.assertEqual(
            sorted(p.name for p in out.iterdir()),
            [f"{k:06d}.png" for k in range(1, 6)],
        )  # the client's own copies
        self.assertTrue(all(f["png"].startswith(str(out)) for f in many["frames"]))
        res = self.frame("resume")
        self.assertEqual(
            (
                res["ok"],
                res["frozen"],
                res["frames"],
                res["presented"],
                res["frame_exact"],
                res["released"],
            ),
            (True, False, 6, 6, True, 4),
        )
        self.assertEqual([c["op"] for c in r.commands], ["step", "step", "resume"])
        self.assertFalse(self.frame("status")["frozen"])

    def test_a_reply_the_device_writes_in_the_run_folder_is_ignored(self) -> None:
        """root ruling 2026-11-22 (DESIGN-agent-experience.md amendment): a device must not forge frame results, even about itself.
        Replies, status and frames planted in the run folder (the place they had before) change nothing the client reports."""
        r = self.runner()
        fz = self.frame("freeze")
        rid = fz["id"]
        forged = self.app_run / (f"frame-step-{rid}")
        forged.mkdir()
        for k in range(4):
            (forged / (f"f{k:05d}.png")).write_bytes(b"\x89PNG forged")
        (self.app_run / (f"frostline-time-scale-{rid}.json")).write_text(
            json.dumps(  # under the old protocol: "the freeze ended"
                {
                    "ok": True,
                    "id": rid,
                    "steps": 99,
                    "missed": 0,
                    "frame_exact": True,
                    "released": 4,
                }
            )
        )
        (self.app_run / (f"frostline-frame-step-{rid}.status")).write_text(
            json.dumps({"id": rid, "state": "done", "interactive": True})
        )
        for seq in range(50):
            (
                self.app_run / (f"frostline-frame-step-{rid}.step-c{seq}.json")
            ).write_text(json.dumps({"ok": True, "index": 41, "frame_exact": True}))
        self.assertEqual(self.frame("status")["frozen"], True)
        dest = self.t / "mine"
        got = self.frame("step", 2, "--out", dest)
        self.assertEqual(
            (got["index"], got["presented"], got["expected"], got["frame_exact"]),
            (1, 2, 2, True),
        )
        self.assertEqual(
            (dest / "000000.png").read_bytes(), b"\x89PNG0"
        )  # the runner's frame, not the planted one
        self.assertTrue(got["steps_log"].startswith(str(self.ctl)))
        res = self.frame("resume")
        self.assertEqual((res["frames"], res["presented"]), (2, 2))  # not the forged 99
        self.assertEqual([c["op"] for c in r.commands], ["step", "resume"])

    def test_frames_are_copied_by_their_computed_name_never_a_path_from_the_reply(
        self,
    ) -> None:
        """threat model (DESIGN-frame-step-surface.md), defence in depth now that frames live in the host-owned control folder:
        a reply naming another file, a frame that is a link, or a file that is no PNG is never copied into the client's folder."""
        secret = self.t / "secret.txt"
        secret.write_text("host secret")
        r = self.runner()
        self.frame("freeze")
        out_dir = self.ctl / ("frame-step-{}".format(r.request["id"]))
        (out_dir / "f00001.png").symlink_to(secret)  # planted before the step
        real_write = r._write

        def forged(
            name: str, doc: dict[str, Any]
        ) -> None:  # the device rewrites the answer to point at the secret
            for f in doc.get("frames") or ():
                f["png"] = str(secret)
            real_write(name, doc)

        r._write = forged
        dest = self.t / "mine"
        got = self.frame("step", 2, "--out", dest)
        self.assertEqual(
            sorted(p.name for p in dest.iterdir()), ["000000.png"]
        )  # frame 1 is a link: not copied
        self.assertNotIn(
            "host secret", (dest / "000000.png").read_text(errors="replace")
        )
        self.assertTrue(
            all(
                f.get("png", "").startswith(str(dest)) or "png" not in f
                for f in got["frames"]
            )
        )
        self.assertIsNone(FRAME.frame_png_copy(out_dir, "../x", dest / "y.png"))
        self.frame("resume")

    def test_dropped_frames_are_flagged_not_counted(self) -> None:
        self.runner(drop={2})
        self.frame("freeze")
        got = self.frame("step", 4)
        self.assertEqual(
            (got["expected"], got["presented"], got["dropped"], got["frame_exact"]),
            (4, 3, [2], False),
        )
        self.assertIn("NOT frame-exact", got["flags"][0])
        self.assertFalse(self.frame("resume")["frame_exact"])

    def test_a_core_without_d251_is_a_typed_refusal(self) -> None:
        self.runner(refuse="core-lacks-d251")
        with self.assertRaises(F.Fail) as e:
            self.frame("freeze")
        self.assertEqual(
            (e.exception.kind, e.exception.extra["code"]),
            ("unsupported", "core-lacks-d251"),
        )
        self.assertIn("4.38 core", e.exception.extra["next"])

    def test_the_pinned_core_capability_controls_availability(self) -> None:
        marker = "frostline-time-page.unsupported"
        (self.app_run / marker).touch()
        self.assertTrue(self.frame("status")["available"])
        (self.ctl / marker).touch()
        status = self.frame("status")
        self.assertEqual(
            (status["available"], status["frozen"], status["code"]),
            (False, False, "core-lacks-d251"),
        )
        for action in ("freeze", "step"):
            with self.assertRaises(F.Fail) as error:
                self.frame(action)
            self.assertEqual(
                (error.exception.kind, error.exception.extra["code"]),
                ("unsupported", "core-lacks-d251"),
            )
        self.assertFalse(list(self.ctl.glob("*.req")))

    def test_the_code_mode_route_steps_with_the_cli_parser(self) -> None:
        from frostline_run_verbs import translate

        _, argv = translate(
            "frame",
            {"pos": ["step", 3], "flags": {"no-save": True}},
            self.t,
            None,
            "d1",
        )
        args = F.parser().parse_args(argv)
        self.assertEqual(
            (args.cmd, args.action, args.n, args.no_save), ("frame", "step", 3, True)
        )

    def test_not_available_on_a_device_started_without_frame_stepping(self) -> None:
        """live frame step: no variant is asked for; an older launch (no FRAMES/display.step) is told to start again"""
        (self.frames / "display.step").unlink()
        ok, why = FRAME.frame_step_available(F, self.session)
        self.assertFalse(ok)
        assert why is not None
        self.assertIn("started without frame stepping", why)
        self.assertNotIn("--variant framestep", why)
        with self.assertRaises(F.Fail) as e:
            self.frame("freeze")
        self.assertEqual(
            (e.exception.kind, e.exception.extra["next"]),
            ("unsupported", "frostline down; frostline up APP"),
        )
        status = self.frame("status")
        self.assertEqual(
            (status["available"], status["next"]),
            (False, "frostline down; frostline up APP"),
        )

    def test_runs_own_reason_when_it_started_without_frame_stepping(self) -> None:
        """run.py frame_step_auto_refusal: CONTROL/frostline-frame-step.off.json says why, and the next step follows its code"""
        (self.frames / "display.step").unlink()
        off = self.ctl / FRAME.FRAME_STEP_OFF
        for code, nxt in (
            ("time-scale", FRAME.OFF_NEXT["time-scale"]),
            ("xct", FRAME.OFF_NEXT["xct"]),
            ("other", "frostline down; frostline up APP"),
        ):
            with self.subTest(code=code):
                off.write_text(
                    json.dumps({"on": False, "why": "because " + code, "code": code})
                )
                with self.assertRaises(F.Fail) as e:
                    self.frame("freeze")
                self.assertIn("because " + code, str(e.exception))
                self.assertEqual(e.exception.extra["next"], nxt)
                self.assertEqual(self.frame("status")["next"], nxt)
        off.write_text("not json")
        self.assertIn("older kit", FRAME.frame_step_available(F, self.session)[1] or "")

    def test_the_device_segment_after_a_freeze(self) -> None:
        """live frame step: the runner's last live commit says where the device clock is; after a freeze it runs behind the host
        by the time it was held, and every host-vs-present comparison maps through it (recorder, tap-ready age, status)"""
        import frostline_record as REC
        from frostline_adapters.tap_shadow import DisplayClock

        state = self.ctl / "frostline-time-page.state.json"
        self.assertIsNone(
            FRAME.device_segment(F, self.session)
        )  # no record: the launch mapping
        self.assertEqual(F._host_offset_ns(self.session), 0)
        doc = {"clock": "live", "n": 1, "host_mono_ns": 5000, "app_mono_ns": 5000}
        state.write_text(json.dumps(doc))
        self.assertIsNone(FRAME.device_segment(F, self.session))  # identity
        state.write_text(json.dumps(dict(doc, app_mono_ns=3000)))  # held 2000 ns
        self.assertEqual(FRAME.device_segment(F, self.session), (1, 5000, 3000))
        self.assertEqual(F._host_offset_ns(self.session), 2000)
        with mock.patch.object(F, "read_session", return_value=self.session):
            self.assertEqual(F._record_time_scale(self.session), (1, 5000, 3000))
        self.assertEqual(REC.dev_clock_ns(9000, 1, 5000, 3000), 7000)
        self.assertEqual(REC.host_clock_ns(7000, 1, 5000, 3000), 9000)
        self.assertEqual(DisplayClock(1, 5000, 3000).host_time(7000), 9000)
        self.assertEqual(
            DisplayClock(1, None).host_time(7000), 7000
        )  # the launch mapping, unchanged
        self.assertEqual(REC.dev_clock_ns(9000, 1, None), 9000)
        self.assertEqual(REC.dev_clock_ns(9000, 4, 1000), 3000)  # (n, epoch): unchanged
        self.assertEqual(REC.host_clock_ns(3000, 4, 1000), 9000)
        state.write_text(
            json.dumps(dict(doc, n=4, app_mono_ns=3000))
        )  # a live switch to 4 after a freeze
        seg = FRAME.device_segment(F, self.session)
        assert seg is not None
        self.assertEqual(REC.dev_clock_ns(9000, *seg), 4000)
        self.assertIsNone(
            F._host_offset_ns(self.session)
        )  # another rate: no cheap comparison
        for bad in (
            dict(doc, clock="unknown", app_mono_ns=3000),
            dict(doc, n=True, app_mono_ns=3000),
            dict(doc, app_mono_ns="3000"),
            dict(doc, n=0, app_mono_ns=3000),
        ):
            state.write_text(json.dumps(bad))
            self.assertIsNone(FRAME.device_segment(F, self.session), bad)
        state.write_text("{")
        self.assertIsNone(FRAME.device_segment(F, self.session))

    def test_freeze_and_resume_are_declarative(self) -> None:
        """root amendment 2026-11-22: set({time: "frozen" | "live"}) maps to freeze/resume, so a device already there is a no-op"""
        self.assertEqual(
            self.frame("resume"), {"ok": True, "frozen": False, "already": True}
        )
        r = self.runner()
        fz = self.frame("freeze")
        again = self.frame("freeze")
        self.assertEqual(
            (again["frozen"], again["already"], again["id"], again["index"]),
            (True, True, fz["id"], -1),
        )
        self.assertEqual(r.commands, [])
        self.frame("resume")
        self.assertEqual(self.frame("resume")["already"], True)

    def test_step_on_a_live_device_freezes_first(self) -> None:
        """step(n) is the one new function: on a live device it freezes first, then steps"""
        r = self.runner()
        got = self.frame("step", 3, "--idle-timeout", "90")
        self.assertEqual(
            (got["froze_first"], got["index"], got["presented"], got["idle_timeout_s"]),
            (True, 2, 3, 90),
        )
        self.assertEqual(r.request["frame_step"]["idle_timeout_s"], 90)
        self.assertNotIn("froze_first", self.frame("step"))
        self.frame("resume")

    def test_a_fixed_take_is_not_ended_or_joined_by_freeze_or_resume(self) -> None:
        (self.ctl / "frostline-frame-step-take1.status").write_text(
            json.dumps({"id": "take1", "state": "paused", "step": 2})
        )
        for action in ("freeze", "resume", "step"):
            with self.assertRaises(F.Fail) as e:
                self.frame(action)
            self.assertEqual(e.exception.kind, "busy", action)

    def test_input_while_frozen_is_queued_for_the_next_step(self) -> None:
        self.runner()
        self.frame("freeze")
        self.assertEqual(
            (FRAME.frame_step_hold(F, self.session) or {})["state"], "frozen"
        )
        self.frame("resume")

    def test_the_protocol_names_are_run_pys(self) -> None:
        for name in (
            "self.ctl_dir / ('frostline-frame-step-%s.cmd' % self.rid)",
            "self.ctl_dir / ('frostline-frame-step-%s.step-%s.json' % (self.rid, seq))",
            "self.ctl_dir / ('frame-step-%s' % self.rid)",
            "ctl / ('frostline-time-scale-%s.json' % rid)",
            "ctl.glob('frostline-time-scale-*.req')",
            "TIME_PAGE['page'].poll(control, record, err, save",
            "self._status(state='frozen'",
            "kw.setdefault('interactive', True)",
            "'core-lacks-d251'",
        ):
            self.assertIn(name, RUN_PY)
        self.assertEqual(FRAME.FRAME_CODES["core-lacks-d251"], "unsupported")


class Review1284(FrameBase):
    """REVIEW-1284.md (tier 2, FIX FIRST): the client half of each finding, as a test that failed before its fix"""

    def test_finding1_an_existing_destination_link_is_replaced_its_target_untouched(
        self,
    ) -> None:
        victim = self.t / "victim.txt"
        victim.write_text("not a frame")
        self.runner()
        self.frame("freeze")
        dest = self.t / "out"
        dest.mkdir()
        (dest / "000001.png").symlink_to(victim)
        got = self.frame("step", 2, "--out", dest)
        self.assertEqual(victim.read_text(), "not a frame")
        self.assertFalse((dest / "000001.png").is_symlink())
        self.assertEqual((dest / "000001.png").read_bytes(), b"\x89PNG1")
        self.assertEqual(got["frames"][1]["png"], str(dest / "000001.png"))
        self.frame("resume")

    def test_finding2_a_dead_runner_is_a_prompt_typed_runner_gone(self) -> None:
        r = self.runner()
        self.frame("freeze")
        r.stop = True  # the runner is killed: its thread stops answering and its page lock goes
        r.join(2)
        self.runner_dies()
        t0 = time.monotonic()
        with self.assertRaises(F.Fail) as e:
            self.frame("step", 600)  # was: up to 60 + 600 x 35 s of waiting
        self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual(
            (e.exception.kind, e.exception.extra["code"]), ("gone", "runner-gone")
        )
        self.assertFalse(
            list(self.ctl.glob("frostline-frame-step-*.cmd")),
            "the unanswered command is withdrawn",
        )
        with self.assertRaises(F.Fail) as e:
            self.frame("status")  # was: the old hold, frozen
        self.assertEqual(e.exception.extra["code"], "runner-gone")
        self.assertIsNone(
            FRAME.frame_step_hold(F, self.session),
            "input is not queued for a step that never comes",
        )

    def test_finding2_the_warden_note_is_reported(self) -> None:
        self.runner()
        self.frame("freeze")
        (self.ctl / "frostline-time-page.warden.json").write_text(
            json.dumps({"clock": "live", "display": "released", "runner": "gone"})
        )
        self.runner_dies()
        with self.assertRaises(F.Fail) as e:
            self.frame("resume")
        self.assertIn(
            "the warden put the clock back to live time and released the display",
            e.exception.message,
        )

    def test_finding2_a_freeze_whose_runner_dies_during_warm_up_is_runner_gone(
        self,
    ) -> None:
        self.runner_dies()  # no runner to take the request
        t0 = time.monotonic()
        with self.assertRaises(F.Fail) as e:
            self.frame("freeze")
        self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual(e.exception.extra["code"], "runner-gone")
        self.assertFalse(
            list(self.ctl.glob("frostline-time-scale-*.req")),
            "the request is withdrawn",
        )

    def test_finding3_an_unknown_clock_is_never_reported_live(self) -> None:
        (self.ctl / "frostline-time-page.state.json").write_text(
            json.dumps({"clock": "unknown", "why": "slot write failed twice"})
        )
        with self.assertRaises(F.Fail) as e:
            self.frame("resume")  # was: {'already': True} (live)
        self.assertEqual(e.exception.extra["code"], "clock-unknown")
        st = self.frame("status")
        self.assertEqual((st["frozen"], st["clock"]), ("unknown", "unknown"))
        with self.assertRaises(F.Fail) as e:
            self.frame("freeze")
        self.assertEqual(e.exception.extra["code"], "clock-unknown")

    def test_finding4_a_second_caller_is_busy_and_the_first_is_answered(self) -> None:
        r = self.runner(per_frame_s=0.02)
        self.frame("freeze")
        results, gate = {}, threading.Barrier(2)

        def call(name: str, n: int) -> None:
            gate.wait()
            if name == "b":
                time.sleep(0.15)  # while a's 30 frames run
            try:
                results[name] = self.frame("step", n)
            except F.Fail as e:
                results[name] = e

        ts = [threading.Thread(target=call, args=x) for x in (("a", 30), ("b", 2))]
        for t in ts:
            t.start()
        for t in ts:
            t.join(20)
        self.assertEqual(results["a"]["index"], 29)
        self.assertIsInstance(results["b"], F.Fail)
        self.assertEqual(
            (results["b"].kind, results["b"].extra["code"]), ("busy", "busy")
        )
        self.assertEqual(
            [c["n"] for c in r.commands],
            [30],
            "the second command never replaced or joined the first",
        )
        self.frame("resume")

    def test_finding4_a_command_already_waiting_is_never_overwritten(self) -> None:
        self.runner()
        fz = self.frame("freeze")
        theirs = self.ctl / ("frostline-frame-step-{}.cmd".format(fz["id"]))
        with mock.patch.object(
            FRAME,
            "_FrameSlot",
            lambda cli, ctl, rid: type("S", (), {"close": lambda self: None})(),
        ):
            # the runner is slow to take a command another caller published: ours must not replace it
            with mock.patch.object(os, "link", side_effect=FileExistsError):
                with self.assertRaises(F.Fail) as e:
                    self.frame("step")
        self.assertEqual(e.exception.kind, "busy")
        self.assertFalse(theirs.exists())

    def test_finding4_a_command_running_for_a_caller_that_left_is_busy(self) -> None:
        self.runner()
        fz = self.frame("freeze")
        st = self.ctl / ("frostline-frame-step-{}.status".format(fz["id"]))
        doc = json.loads(st.read_text())
        st.write_text(json.dumps(dict(doc, state="stepping", seq="cDEAD", step=3)))
        with self.assertRaises(F.Fail) as e:
            self.frame("resume")
        self.assertEqual(e.exception.kind, "busy")
        st.write_text(json.dumps(doc))
        self.frame("resume")

    def test_finding4_withdrawal_removes_only_the_callers_own_command(self) -> None:
        path = self.ctl / "frostline-frame-step-x.cmd"
        path.write_text(json.dumps({"op": "step", "seq": "cOTHER"}))
        self.assertFalse(FRAME._frame_withdraw(path, "cMINE"))
        self.assertEqual(json.loads(path.read_text())["seq"], "cOTHER")
        path.write_text(json.dumps({"op": "step", "seq": "cMINE"}))
        self.assertTrue(FRAME._frame_withdraw(path, "cMINE"))
        self.assertFalse(path.exists())

    def test_finding4_request_ids_never_collide(self) -> None:
        with mock.patch.object(time, "time", return_value=1700000000.0):
            ids = {FRAME._frame_rid("frz") for _ in range(200)}
        self.assertEqual(len(ids), 200)

    def test_finding4_a_freeze_that_lost_the_race_is_typed_busy(self) -> None:
        self.runner(refuse="busy")
        with self.assertRaises(F.Fail) as e:
            self.frame("freeze")
        self.assertEqual(
            (e.exception.kind, e.exception.extra["code"]), ("busy", "busy")
        )

    def test_finding8_a_png_is_named_only_for_a_frame_the_runner_saved_and_that_is_there(
        self,
    ) -> None:
        r = self.runner(drop={1}, unsaved={2})
        fz = self.frame("freeze")
        got = self.frame("step", 4)  # the default (no --out) path branch
        pngs = {f["index"]: f.get("png") for f in got["frames"]}
        self.assertIsNotNone(pngs[0])
        self.assertIsNone(pngs[1], "a dropped frame has no PNG")
        self.assertIsNone(pngs[2], "a frame the runner did not save has no PNG")
        (
            self.ctl / ("frame-step-{}".format(fz["id"])) / "f00003.png"
        ).unlink()  # gone by the time we answer
        r.unsaved = set()
        got = self.frame("step", 1)
        self.assertTrue(got["frames"][0].get("png"))
        os.unlink(got["frames"][0]["png"])
        self.frame("resume")

    def test_finding8_an_incomplete_step_log_is_flagged(self) -> None:
        self.runner(no_log=True)
        self.frame("freeze")
        got = self.frame("step", 70)
        self.assertIs(got["steps_log_complete"], False)
        self.assertTrue(
            any("steps_log is missing 70 of 70" in f for f in got["flags"]),
            got.get("flags"),
        )
        self.frame("resume")

    def test_finding8_a_complete_step_log_is_not_flagged(self) -> None:
        self.runner()
        self.frame("freeze")
        got = self.frame("step", 70)
        self.assertNotIn("steps_log_complete", got)
        self.assertEqual(len(got["frames"]), 60)
        self.frame("resume")


if __name__ == "__main__":
    unittest.main()
