"""fl.each(devices, fn, {args, timeout}): fn on each device at once, each in a run of its own (DESIGN-multidev 2a, PR 7).

The fan-out is the Go front's (`frostline _each`, canon/go/cli/each); the broker only hands it the request and lends the device
run locks the run holds. The guest is node running the real prelude against a real Broker (codemode_bridge.py), with the front's
`_each` replaced by a fake that records what it was asked and what it saw on disk while it ran.
"""

import json
import os
import shutil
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

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


def cli(argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
    return {"ok": True, "cmd": argv[3]}


FAKE_FRONT = r"""
import json, os, subprocess, sys, time
from pathlib import Path
out, state = Path(os.environ["FAKE_EACH_OUT"]), Path(os.environ["FAKE_EACH_STATE"])
request = json.loads(sys.stdin.buffer.read())
lends = {p.name: [json.loads(p.read_text()), p.stat().st_mode & 0o777] for p in state.glob("run-dev-*.lend")}
(out / "request.json").write_text(json.dumps({"argv": sys.argv[1:], "request": request, "lends": lends}))
if os.environ.get("FAKE_EACH_HANG"):   # a child run's launcher that would go on driving its device
    child = subprocess.Popen(["sleep", "60"])
    (out / "pids").write_text("%d %d" % (os.getpid(), child.pid))
    time.sleep(60)
print(os.environ["FAKE_EACH_REPLY"])
"""


class Front:
    """the front's `_each`: a real process (FAKE_FRONT) in place of SEARCH_FRONT that answers REPLY and records the request and
    the lend files it found while it ran; HANG: it starts a child and hangs instead"""

    def __init__(
        self, case: unittest.TestCase, reply: dict[str, Any], hang: bool = False
    ) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="fe-"))
        case.addCleanup(shutil.rmtree, self.dir, True)
        self.path = self.dir / "front"
        self.path.write_text(f"#!{sys.executable} -I\n{FAKE_FRONT}")
        self.path.chmod(0o700)
        self.env = {
            "FAKE_EACH_OUT": str(self.dir),
            "FAKE_EACH_STATE": str(RUN.state_dir()),
            "FAKE_EACH_REPLY": json.dumps(reply),
        }
        if hang:
            self.env["FAKE_EACH_HANG"] = "1"

    def seen(self) -> dict[str, Any] | None:
        path = self.dir / "request.json"
        return json.loads(path.read_text()) if path.exists() else None

    @property
    def requests(self) -> list[dict[str, Any]]:
        seen = self.seen()
        return [seen["request"]] if seen else []

    def lends(self, names: list[str]) -> dict[str, list[Any]]:
        files = (self.seen() or {}).get("lends", {})
        return {
            name: files.get(f"run-dev-{RUN.device_key(name)}.lend") for name in names
        }


def broker(
    capture_images: bool = False, token_policy: dict[str, Any] | None = None
) -> RUN.Broker:
    return RUN.Broker(
        cli,
        run_id="r-bridge",
        device="d1",
        journal=False,
        deadline=time.monotonic() + 60,
        timeout=60,
        capture_images=capture_images,
        token_policy=token_policy,
    )


class Each(unittest.TestCase):
    def run_script(
        self,
        script: str,
        reply: dict[str, Any],
        capture_images: bool = False,
        token_policy: dict[str, Any] | None = None,
    ) -> tuple[str, RUN.Broker, Front]:
        front = Front(self, reply)
        b = broker(capture_images, token_policy)
        with (
            mock.patch.object(RUN, "SEARCH_FRONT", front.path),
            mock.patch.dict(os.environ, front.env),
        ):
            code, out, b = bridge.run_guest(script, cli, broker=b)
        self.addCleanup(b.teardown)
        self.assertEqual(code, 0, out)
        return out, b, front

    def test_fl_each_hands_the_front_its_devices_the_callbacks_source_and_json_args(
        self,
    ) -> None:
        reply = {
            "ok": False,
            "failed": ["b"],
            "call_ms": 900,
            "calls": 5,
            "images": [{"device": "d1", "data": PNG}],
            "devices": [
                {"device": "d1", "ok": True, "value": {"n": 2}, "calls": 3},
                {
                    "device": "b",
                    "ok": False,
                    "error": "timeout",
                    "message": "script ran past its 10 s limit",
                    "calls": 2,
                },
            ],
        }
        out, b, front = self.run_script(
            'd.all([d, "b"]).status();\n'
            'const r = fl.each([d, "b"], (d, args) => ({n: args.n + 1}), {args: {n: 1}, timeout: 30});\n'
            "return [r.ok, r.failed, r.devices.map(x => x.ok ? x.value.n : x.error)];",
            reply,
            capture_images=True,
        )
        self.assertEqual(
            json.loads(out.strip().splitlines()[-1]), [False, ["b"], [2, "timeout"]]
        )
        request = front.requests[0]
        self.assertEqual(
            (
                request["devices"],
                request["source"],
                request["args"],
                request["timeout"],
            ),
            (["d1", "b"], "(d, args) => ({n: args.n + 1})", '{"n":1}', 30),
        )
        self.assertEqual(
            request["lent"], ["d1", "b"]
        )  # its own device and the group member it holds
        self.assertRegex(request["nonce"], r"^[0-9a-f]{20}$")
        self.assertTrue(0 < request["timeout_s"] <= 60)
        self.assertEqual(
            request["calls_each"], (RUN.MAX_CALLS - 4) // 2
        )  # status x3 (d.all) and fl.each were charged first
        self.assertEqual((front.seen() or {}).get("argv"), ["_each"])
        self.assertEqual(
            front.lends(["d1", "b"]),
            {
                name: [
                    {
                        "run_id": request["nonce"],
                        "pid": os.getpid(),
                        "started": mock.ANY,
                    },
                    0o600,
                ]
                for name in ("d1", "b")
            },
        )  # written by this run, the lock's holder, for this call only
        for name in ("d1", "b"):  # the lends end with fl.each
            self.assertFalse(
                (RUN.state_dir() / f"run-dev-{RUN.device_key(name)}.lend").exists()
            )
        self.assertEqual(b.calls, 4 + 5)
        self.assertEqual([r["reason"] for r in b.image_reasons], ["fl.each on d1"])

    def test_a_device_the_run_does_not_hold_is_not_lent(self) -> None:
        reply = {
            "ok": True,
            "failed": [],
            "calls": 1,
            "call_ms": 1,
            "devices": [{"device": "c", "ok": True, "value": None, "calls": 1}],
        }
        out, _, front = self.run_script(
            'return fl.each(["c"], d => d.status().ok).devices[0].value', reply
        )
        self.assertEqual((front.requests[0]["lent"], out.strip()), ([], "null"))

    def test_a_refused_shape_throws_before_anything_is_sent(self) -> None:
        out, _, front = self.run_script(
            "const seen = [];\n"
            "for (const f of [() => fl.each(d, x => 1), () => fl.each([d], 1), () => fl.each([d], x => 1, {bogus: 1}),\n"
            "                 () => fl.each([d], x => 1, {args: () => 1}), () => fl.each([d], Math.max), () => fl.each([7], x => 1)]) {\n"
            "    try { f(); seen.push('ran'); } catch (e) { seen.push(e instanceof TypeError && e.message.startsWith('fl.each ')); }\n"
            "}\n"
            "return seen;",
            {},
        )
        self.assertEqual(json.loads(out.strip().splitlines()[-1]), [True] * 6)
        self.assertEqual(front.requests, [])

    def test_fl_each_is_refused_inside_fl_each_and_under_a_token(self) -> None:
        script = "try { fl.each([d], x => 1); return 'ran'; } catch (e) { return e.code + ': ' + e.message; }"
        with mock.patch.dict(os.environ, {"FROSTLINE_EACH_CHILD": "1"}):
            out, b, front = self.run_script(script, {})
        self.assertIn("usage: fl.each runs from a script of your own session", out)
        self.assertIsNone(b.first_failure)  # the script's to catch: the run goes on
        out, _, front = self.run_script(
            script,
            {},
            token_policy={
                "scopes": ["drive"],
                "devices": ["d1"],
                "name": "each",
                "hash": "5" * 64,
            },
        )
        self.assertIn("not under a token", out)
        self.assertEqual(front.requests, [])

    def test_a_script_never_sets_the_requests_own_keys(self) -> None:
        """REVIEW-2110 F1: the prelude's rpc is in the script's scope; any key but devices, source, args and timeout is refused,
        so a script cannot set its children's time or call share (the Go side also refuses folded spellings)"""
        tries = [
            {"timeout_\u017f": 400},
            {"call\u017f_each": 1999},
            {"TIMEOUT_S": 400},
            {"calls_each": 1999},
            {"nonce": "0" * 20},
        ]
        out, b, front = self.run_script(
            "const seen = [];\n"
            f"for (const extra of {json.dumps(tries)}) {{\n"
            "    const r = rpc('each', {devices: [null], source: 'd => 1', args: 'null', timeout: null, ...extra});\n"
            "    seen.push(r.ok === false ? r.error + ': ' + r.message.slice(0, 45) : 'ran');\n"
            "}\n"
            "return seen;",
            {},
        )
        self.assertEqual(
            json.loads(out.strip().splitlines()[-1]),
            ["usage: fl.each takes devices, fn and {args, timeout}"] * len(tries),
        )
        self.assertEqual(front.requests, [])
        self.assertIsNone(b.first_failure)

    def test_teardown_kills_a_running_fl_each_and_ends_its_lends(self) -> None:
        """REVIEW-2110 F2: a run that ends (cancelled, timed out) kills `_each` and the child runs' launchers in its process group"""
        front = Front(self, {}, hang=True)
        b = broker()
        done: list[Any] = []
        with (
            mock.patch.object(RUN, "SEARCH_FRONT", front.path),
            mock.patch.dict(os.environ, front.env),
        ):
            guest = threading.Thread(
                target=lambda: done.append(
                    bridge.run_guest(
                        "try { fl.each([d], d => 1); return 'ran'; } catch (e) { return e.code + ': ' + e.message; }",
                        cli,
                        broker=b,
                    )
                )
            )
            guest.start()
            pids = front.dir / "pids"
            deadline = time.monotonic() + 20
            while not pids.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            each_pid, child_pid = map(int, pids.read_text().split())
            lend = RUN.state_dir() / f"run-dev-{RUN.device_key('d1')}.lend"
            self.assertTrue(lend.exists())
            b.teardown()  # what run_script's cleanup does on SIGTERM, timeout or failure
            guest.join(20)
        self.assertFalse(guest.is_alive())
        for pid in (each_pid, child_pid):
            self.assertTrue(gone(pid), pid)
        self.assertFalse(lend.exists())
        code, out, _ = done[0]
        self.assertIn("usage: fl.each ended without its rows", out)


def gone(pid: int, wait_s: float = 5.0) -> bool:
    """PID has exited (a zombie not yet reaped by its new parent counts as exited)"""
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        try:
            if (
                Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
                == "Z"
            ):
                return True
        except (OSError, IndexError):
            return True
        time.sleep(0.05)
    return False


class LentLock(unittest.TestCase):
    """acquire_run_locks: a child run of fl.each takes only a slot on a device whose lock its parent holds and lends it"""

    def lend(self, device: str, nonce: str, pid: int | None = None) -> Path:
        path = RUN.state_dir() / f"run-dev-{RUN.device_key(device)}.lend"
        path.write_text(
            json.dumps(
                {"run_id": nonce, "pid": pid or os.getpid(), "started": time.time()}
            )
        )
        self.addCleanup(path.unlink, missing_ok=True)
        return path

    def test_a_lent_lock_is_used_only_while_its_holder_lends_it_under_that_nonce(
        self,
    ) -> None:
        parent, _ = RUN.acquire_run_locks("lx", 50, "r-parent")
        self.assertIsNotNone(parent)
        self.lend("lx", "0123456789abcdef0123")
        child, busy = RUN.acquire_run_locks(
            "lx", 50, "r-child", lent="0123456789abcdef0123"
        )
        self.assertIsNotNone(child, busy)
        self.assertEqual(
            len(child.fds), 1
        )  # its member slot only: the device lock stays the parent's
        info = RUN.state_dir() / f"run-dev-{RUN.device_key('lx')}.json"
        child.release()
        self.assertEqual(
            json.loads(info.read_text())["run_id"], "r-parent"
        )  # the holder's record is the parent's still
        refused, busy = RUN.acquire_run_locks(
            "lx", 50, "r-other", lent="ffffffffffffffffffff"
        )
        self.assertIsNone(refused)
        self.assertEqual(busy[0], "device")
        self.lend(
            "lx", "0123456789abcdef0123", pid=os.getppid()
        )  # a live process, but not the lock's holder (REVIEW-2110 F3)
        refused, busy = RUN.acquire_run_locks(
            "lx", 50, "r-other", lent="0123456789abcdef0123"
        )
        self.assertIsNone(refused)
        self.assertEqual(busy[0], "device")
        parent.release()
        own, _ = RUN.acquire_run_locks(
            "lx", 50, "r-child2", lent="0123456789abcdef0123"
        )  # nothing holds it: an ordinary lock
        self.assertIsNotNone(own)
        self.assertEqual(len(own.fds), 2)
        own.release()


class Record(unittest.TestCase):
    def test_a_record_is_written_whole_at_0600_and_never_through_a_link(self) -> None:
        folder = Path(tempfile.mkdtemp(prefix="wr-"))
        self.addCleanup(shutil.rmtree, folder, True)
        target, path = folder / "elsewhere", folder / "run-dev-x.lend"
        target.write_text("keep")
        path.symlink_to(target)
        RUN.write_record(path, {"run_id": "n"})
        self.assertFalse(path.is_symlink())
        self.assertEqual(
            (
                json.loads(path.read_text()),
                path.stat().st_mode & 0o777,
                target.read_text(),
            ),
            ({"run_id": "n"}, 0o600, "keep"),
        )
        (folder / f"run-dev-x.lend.{os.getpid()}.tmp").symlink_to(
            target
        )  # a link planted at the temporary name
        with self.assertRaises(OSError):
            RUN.write_record(path, {"run_id": "m"})
        self.assertEqual(target.read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
