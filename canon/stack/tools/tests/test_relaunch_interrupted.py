"""W2-observe soak (lab 6) and REVIEW-1586: a relaunch stopped at any point must leave a true record, never `relaunching` with
nobody working on it, and never a pending request for the runner to carry out later. The real relaunch step (the host part of the Go core's `relaunch`) runs in a child
process (parsed by the real parser, armed with the caller's limit, run through its step) against a fixture
session; the test plays the runner: it takes the request, archives frames/ and starts a new app on cue."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import session_store_fake as SSF  # noqa: E402

SECOND_SIGNAL = r"""
import os, signal, sys, time
sys.path.insert(0, sys.argv[1])
import frostline_core
from frostline_commands import lifecycle as L
settled = []
L._settle_relaunch = lambda host, run: settled.append("settled")
def at_the_settle(frame, event, arg):
    if event == "call" and frame.f_code is L._settle_shielded.__code__:
        os.kill(os.getpid(), signal.SIGTERM)
try:
    with L._relaunch_state_restored(None, None):
        sys.settrace(at_the_settle)
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(5)
except KeyboardInterrupt:
    print("interrupted")
except BaseException as error:
    print(type(error).__name__)
sys.settrace(None)
print(*settled)
"""

CHILD = r"""
import json, os, sys, time
from pathlib import Path
d = Path(sys.argv[1])
sys.path.insert(0, sys.argv[2])
argv = json.loads(sys.argv[3])
TESTS = sys.argv[4]
os.environ['FROSTLINE_HOME'] = str(Path(sys.argv[2]).parents[1])
os.environ['FROSTLINE_STATE'] = str(d)
sys.argv = ['frostline']
sys.dont_write_bytecode = True
sys.path.insert(0, TESTS)
import session_store_fake
import frostline_core as F
from frostline_commands import lifecycle
from frostline_commands.host import Host
import session_store_fake as SSF  # noqa: E402

ctl, frames = d / 'control', d / 'app' / 'frames'
ctl.mkdir(parents=True, exist_ok=True)
frames.mkdir(parents=True, exist_ok=True)


def number(name, default):
    while True:
        try:
            said = (d / name).read_text()
        except OSError:
            return default
        if said:   # empty: the test is writing it at this moment. Taken as DEFAULT, the app from before was seen on the screen again
            return int(said)
        time.sleep(0.001)


def control_write(cfd, name, body):
    tmp = ctl / ('.' + name + '.tmp')
    tmp.write_text(json.dumps(body))
    os.rename(tmp, ctl / name)


class Watch:   # the new generation reaches home only when the test says so (a `home` file)
    def __init__(self, *a, **k):
        self.first_ui, self.deferred_candidate, self.by = None, None, None
        self.frame_wait, self.ready_wait_ms, self.reason, self.tree, self.pixel = None, None, None, 1.0, None
        with (d / 'watches').open('a') as seen:   # one for each app the relaunch waits for
            seen.write('.')

    def _find(self):
        pass

    def app_replaced(self, cycle):
        pass

    def ready(self):
        return time.time() if (d / 'home').exists() else None

    def poll(self):
        pass

    def poll_first(self):   # the first picture is there when the test says so (a `first-ui` file)
        self.first_ui = self.first_ui or ((d / 'first-ui').exists() and time.time()) or None
        return self.first_ui is not None

    def interval(self):
        return 0.05


F.STATE = d
F.supervisor_alive = lambda s: not (d / 'supervisor-gone').exists()
F.live_session = lambda need_ready=True: F.read_session_raw()
F.frames = lambda s: frames
F.counter_path = lambda s, name: d / ('counter-' + name)
F._generation = lambda fr: number('gen', 1)
F.app_pid = lambda s: number('app-pid', 4242) or None   # 0: it is gone
F.expire_rows = lambda s: None
F.frame_bytes = lambda s, **k: None
F.context_id = lambda fr: 'ctx-2' if (d / 'home').exists() else None
F.counter_set = lambda *a, **k: None
F._relaunch_stage = lambda s, a, **k: None
F.ReadyWatch = F.HomeWatch = Watch
F.control_dir = lambda app_run: (os.open(str(ctl), os.O_RDONLY), ctl)
F.control_write = control_write
ns = F.parser().parse_args(['relaunch', *argv])   # the caller's words, as the core hands them to the step
import argparse
step = argparse.Namespace(argv=json.dumps(argv), app_path=None)
lifecycle.RELAUNCH_CLEANUP_S = float(os.environ.get('FL_TEST_CLEANUP_S') or lifecycle.RELAUNCH_CLEANUP_S)
lifecycle.EXIT_RECEIPT_S = float(os.environ.get('FL_TEST_RECEIPT_S') or lifecycle.EXIT_RECEIPT_S)
disarm = F.G.arm('_runtime', F.G.limit_s(ns, 1), True, ())   # the core's limit on the step is the caller's
try:
    lifecycle.relaunch_step(step, Host(vars(F), entry_file=F.CLI_FILE))
except F.Fail as e:
    print(json.dumps({'error': e.kind, 'message': e.message, **{k: e.extra.get(k) for k in ('next', 'app_ended')}}), flush=True)
    sys.exit(3)
finally:
    disarm()
"""


DEADLINE_S, WAITS_END_S = 64, 4


class RelaunchCase(unittest.TestCase):
    """a fixture session and the real relaunch step in a child; the test plays the runner"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        (self.d / "run").mkdir()
        os.environ["FL_FAKE_SESSIONS"] = str(self.d / "sessions.json")
        self.addCleanup(os.environ.pop, "FL_FAKE_SESSIONS", None)
        session = {
            "id": "s1",
            "state": "ready",
            "app_run": str(self.d / "app"),
            "run": str(self.d / "run"),
            "supervisor_pid": os.getpid(),
            "t_up": time.time() - 100,
            "frames": str(self.d / "app" / "frames"),
            "generation": 1,
        }
        SSF.put(self.d, session)
        for name in ("plan", "text", "context"):
            (self.d / ("counter-" + name)).write_text("7")

    def record(self) -> dict:
        return SSF.get(self.d)

    def start(
        self, *argv: str, env: dict[str, str] | None = None
    ) -> subprocess.Popen[str]:
        child = subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-c",
                CHILD,
                str(self.d),
                str(TOOLS),
                json.dumps(list(argv)),
                str(Path(__file__).resolve().parent),
            ],
            env=dict(
                os.environ,
                TMPDIR=str(self.d),
                FL_FAKE_SESSIONS=str(self.d / "sessions.json"),
                **(env or {}),
            ),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(lambda: child.poll() is None and child.kill())
        return child

    def wait_for(
        self, child: subprocess.Popen[str], ready: Callable[[], bool], what: str
    ) -> None:
        end = time.time() + 30
        while time.time() < end and child.poll() is None:
            if ready():
                return
            time.sleep(0.02)
        self.fail(f"{what}: {child.communicate(timeout=5)}")

    def request(self) -> Path | None:
        reqs = sorted((self.d / "control").glob("frostline-relaunch-*.req"))
        return reqs[0] if reqs else None

    def take(self, child: subprocess.Popen[str]) -> None:
        """the runner: take the request (a rename, as relaunch_take does) and archive frames/"""
        self.wait_for(child, lambda: self.request() is not None, "no request written")
        req = self.request()
        assert req is not None
        os.rename(req, req.with_suffix(".taken"))
        (self.d / "app" / "frames.g1").mkdir()

    def stop(self, child: subprocess.Popen[str], *signums: int) -> None:
        for signum in signums:
            child.send_signal(signum)
        child.communicate(timeout=2)  # the core's SIGKILL comes 2 s after its SIGINT


class RelaunchInterrupted(RelaunchCase):
    def test_p2_a_pending_request_is_withdrawn_and_the_session_is_ready(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum):
                self.setUp()
                child = self.start()
                self.wait_for(
                    child, lambda: self.request() is not None, "no request written"
                )
                self.stop(child, signum)
                self.assertEqual(self.record()["state"], "ready")
                self.assertIsNone(
                    self.request(),
                    "the runner could still carry out the stopped relaunch",
                )
                self.assertTrue(list((self.d / "control").glob("*.withdrawn")))

    def test_a_relaunch_on_a_phone_whose_server_died_ends_at_once(self) -> None:
        """it polled on for 40 s and said `timeout`: the supervisor lives on while it clears up, and no new app can come"""
        for taken in (False, True):
            with self.subTest(taken=taken):
                self.setUp()
                (self.d / "app-pid").write_text(str(os.getpid()))
                child = self.start()
                self.wait_for(child, lambda: self.request() is not None, "no request")
                if taken:
                    self.take(child)
                died = {"pid": 5, "exit_signal": "SIGABRT", "generation": 7}
                result = self.d / "app" / "result.json"
                result.with_suffix(".new").write_text(
                    json.dumps({"server_death": died})
                )
                result.with_suffix(".new").rename(result)
                said = json.loads(child.communicate(timeout=10)[0])
                self.assertEqual(said["error"], "gone")
                self.assertIn(
                    "the phone's server died: darlingserver died (SIGABRT) into generation 7",
                    said["message"],
                )

    def test_p4_a_taken_request_with_no_new_app_is_reported_abandoned(self) -> None:
        (self.d / "app-pid").write_text(str(os.getpid()))  # a process that runs
        child = self.start()
        self.take(child)
        self.wait_for(
            child,
            lambda: not (self.d / "counter-plan").exists(),
            "never reached the spawn wait",
        )
        self.stop(child, signal.SIGINT)
        rec = self.record()
        self.assertEqual(rec["state"], "relaunching")
        self.assertEqual(rec["relaunch_abandoned"]["t0"], rec["relaunch_t0"])
        self.assertIn("frames_archived", rec["relaunch_abandoned"]["phase"])
        self.assertEqual(rec["relaunched_pids"], [os.getpid()])

    def test_p5_a_taken_request_with_a_new_app_alive_is_ready_on_the_new_generation(
        self,
    ) -> None:
        child = self.start()
        self.take(child)
        (self.d / "gen").write_text("2")
        (self.d / "app-pid").write_text("5555")
        self.wait_for(
            child,
            lambda: not (self.d / "counter-plan").exists(),
            "never reached the spawn wait",
        )
        time.sleep(0.3)  # into the home wait
        self.stop(child, signal.SIGINT)
        rec = self.record()
        self.assertEqual((rec["state"], rec["generation"]), ("ready", 2))
        self.assertIsNone(rec.get("relaunch_abandoned"))
        self.assertFalse(
            any(
                (self.d / ("counter-" + n)).exists()
                for n in ("plan", "text", "context")
            )
        )

    def test_p3_taken_with_a_new_app_before_the_command_saw_it_clears_the_stale_counters(
        self,
    ) -> None:
        # the runner took the request and the new app is up, but the command is still in its first wait (no archive seen):
        # the settle does what the command would have done after the archive
        child = self.start()
        self.wait_for(child, lambda: self.request() is not None, "no request written")
        req = self.request()
        assert req is not None
        os.rename(req, req.with_suffix(".taken"))
        (self.d / "gen").write_text("2")
        (self.d / "app-pid").write_text("5555")
        time.sleep(0.2)
        self.stop(child, signal.SIGINT)
        rec = self.record()
        self.assertEqual((rec["state"], rec["generation"]), ("ready", 2))
        self.assertFalse(
            any(
                (self.d / ("counter-" + n)).exists()
                for n in ("plan", "text", "context")
            )
        )

    def test_a_new_relaunch_clears_an_earlier_abandoned_mark(self) -> None:
        # REVIEW-1586 S4: the mark of an abandoned relaunch never outlives the next relaunch's own mark
        rec = self.record()
        abandoned = {"t0": 1.0, "phase": {}, "at": 2.0}
        earlier = dict(
            rec, state="relaunching", relaunch_t0=1.0, relaunch_abandoned=abandoned
        )
        SSF.put(self.d, earlier)
        child = self.start()
        self.wait_for(child, lambda: self.request() is not None, "no request written")
        self.assertIsNone(self.record().get("relaunch_abandoned"))
        self.stop(child, signal.SIGINT)
        self.assertEqual(self.record()["state"], "ready")
        self.assertIsNone(self.record().get("relaunch_abandoned"))

    def test_a_finished_relaunch_is_recorded(self) -> None:
        child = self.start()
        self.take(child)
        (self.d / "gen").write_text("2")
        (self.d / "app-pid").write_text("5555")
        (self.d / "home").write_text("")
        out, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0, (out, err))
        rec = self.record()
        self.assertEqual(
            (rec["state"], rec["generation"], rec["context"]), ("ready", 2, "ctx-2")
        )
        self.assertEqual(len(rec["relaunches"]), 1)
        # the call is over: the runner starts no further generation by itself, which no record would name
        self.assertTrue((self.d / "control" / "relaunch-over.g2").exists())

    def test_a_finished_relaunch_never_puts_a_stopping_session_back_to_ready(
        self,
    ) -> None:
        # REVIEW-1586 r2: the success write is a compare-and-set on this relaunch's own record
        child = self.start()
        self.take(child)
        (self.d / "gen").write_text("2")
        (self.d / "app-pid").write_text("5555")
        self.wait_for(
            child,
            lambda: not (self.d / "counter-plan").exists(),
            "never reached the spawn wait",
        )
        rec = self.record()
        SSF.put(self.d, dict(rec, state="stopping"))  # a down started meanwhile
        (self.d / "home").write_text("")
        out, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 3, (out, err))
        self.assertEqual(json.loads(out.splitlines()[-1])["error"], "session")
        rec = self.record()
        self.assertEqual(rec["state"], "stopping")
        self.assertNotIn("relaunches", rec)

    def deadline_relaunch(self) -> subprocess.Popen[str]:
        """a relaunch under the caller's --deadline whose waits end 4 s after the guard is armed, with the rest of the limit
        kept for the settle. No stall of the box uses that up: with the product's 3 s margin one read of 3.5 s inside the
        settle let the guard fire first (12-04, two runners). Exit 3 is the relaunch's own answer, so it ended before the
        guard; a relaunch that waits past its budget is the guard's or `communicate`'s to fail"""
        return self.start(
            "--deadline",
            str(DEADLINE_S),
            env={"FL_TEST_CLEANUP_S": str(DEADLINE_S - WAITS_END_S)},
        )

    def test_the_callers_deadline_ends_the_spawn_wait_cleanly(self) -> None:
        child = self.deadline_relaunch()
        self.take(child)
        out, err = child.communicate(timeout=45)
        self.assertEqual(child.returncode, 3, err)
        reply = json.loads(out.splitlines()[-1])
        self.assertIn("caller's time limit", reply["message"])
        self.assertIn(
            "still switching generations", reply["message"]
        )  # REVIEW-1586 S5: never "restored" here
        self.assertTrue(reply["next"].startswith("frostline relaunch"), reply)
        rec = self.record()
        self.assertEqual(rec["state"], "relaunching")
        self.assertIn("relaunch_abandoned", rec)

    def test_the_callers_deadline_ends_the_home_wait_cleanly(self) -> None:
        child = self.deadline_relaunch()
        self.take(child)
        (self.d / "gen").write_text("2")
        (self.d / "app-pid").write_text("5555")
        out, err = child.communicate(timeout=45)
        self.assertEqual(child.returncode, 3, err)
        reply = json.loads(out.splitlines()[-1])
        self.assertIn("caller's time limit", reply["message"])
        self.assertIn("the session state was restored", reply["message"])
        self.assertEqual(
            (self.record()["state"], self.record()["generation"]), ("ready", 2)
        )

    def test_a_stopped_relaunch_with_its_supervisor_gone_marks_the_session_failed(
        self,
    ) -> None:
        child = self.start()
        self.wait_for(child, lambda: self.request() is not None, "no request written")
        (self.d / "supervisor-gone").write_text("")
        self.stop(child, signal.SIGINT)
        self.assertEqual(self.record()["state"], "failed")

    def test_a_record_changed_by_someone_else_is_left_alone(self) -> None:
        child = self.start()
        self.wait_for(child, lambda: self.request() is not None, "no request written")
        rec = self.record()
        SSF.put(self.d, dict(rec, state="stopping"))  # a down started meanwhile
        self.stop(child, signal.SIGINT)
        self.assertEqual(self.record()["state"], "stopping")

    def test_a_second_signal_on_the_way_to_the_settle_does_not_skip_it(self) -> None:
        """the window the back-to-back test below hit once on a loaded box (12-03, `relaunching`): the second signal is
        sent here at exactly that moment, as the settle is entered and before it can hold signals itself"""
        done = subprocess.run(
            [sys.executable, "-B", "-c", SECOND_SIGNAL, str(TOOLS)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env=dict(
                os.environ,
                FROSTLINE_HOME=str(TOOLS.parent),
                FROSTLINE_STATE=str(self.d / "state"),
            ),
        )
        self.assertEqual(done.stdout.split(), ["interrupted", "settled"], done.stderr)

    def test_two_signals_back_to_back_still_settle_the_record(self) -> None:
        for _ in range(10):
            self.setUp()
            child = self.start()
            self.wait_for(
                child, lambda: self.request() is not None, "no request written"
            )
            self.stop(child, signal.SIGINT, signal.SIGTERM)
            self.assertEqual(self.record()["state"], "ready")
            self.assertIsNone(self.request())


if __name__ == "__main__":
    unittest.main()
