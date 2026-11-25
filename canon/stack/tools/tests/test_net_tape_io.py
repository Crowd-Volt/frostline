"""lane net-replay r2 (REVIEW-1285 finding 10, 9): the hook's C transport (runtime/demoapp-launch/net_tape_io.c), built
with the host compiler and driven against the real broker. The same file is compiled into net_tape.m for the app, where its
fl_io table holds the host libc from Darling's _elfcalls. Skipped when the box has no C compiler."""

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import unittest
from collections.abc import Mapping
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
SRC = HERE.parents[2] / "runtime" / "demoapp-launch"
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_net as N  # noqa: E402

CC = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")


@unittest.skipUnless(
    CC and sys.platform.startswith("linux"), "needs a C compiler on Linux"
)
class HookTransport(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.d = scratch_dir(prefix="fl-netio-")
        assert CC is not None
        cls.exe = os.path.join(cls.d, "netio")
        subprocess.run(
            [
                CC,
                "-std=c11",
                "-D_GNU_SOURCE",
                "-O1",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-I",
                str(SRC),
                str(SRC / "net_tape_io.c"),
                str(Path(__file__).with_name("fixtures") / "net_tape_io_test.c"),
                "-o",
                cls.exe,
            ],
            check=True,
            timeout=120,
        )

    def setUp(self) -> None:
        os.umask(0o002)
        self.w = scratch_dir(cleanup=self.addCleanup, prefix="fl-netio-")

    def run_io(
        self,
        path: str,
        frame: Mapping[str, object] | bytes,
        uid: int | None = None,
        pid: int = 0,
        max_reply: int = 16 << 20,
        timeout_ms: int = 5000,
    ) -> tuple[str, bytes]:
        data = frame if isinstance(frame, bytes) else json.dumps(frame).encode()
        p = subprocess.run(
            [
                self.exe,
                path,
                str(os.getuid() if uid is None else uid),
                str(pid),
                str(max_reply),
                str(timeout_ms),
            ],
            input=data,
            capture_output=True,
            timeout=60,
        )
        head, _, rest = p.stdout.partition(b"\n")
        return head.decode().split()[0][3:], rest

    def test_round_trip_with_broker_identity(self) -> None:
        b = N.Broker(
            "record",
            N.tape_path(os.path.join(self.w, "t"), "x"),
            os.path.join(self.w, "c"),
            guest_parent=self.w,
            device_cgroup=N.own_cgroup(),
        ).start()
        self.addCleanup(b.shutdown)
        frame = {
            "op": "record",
            "n": 0,
            "request": {
                "method": "GET",
                "url": "https://h/a",
                "headers": {},
                "body_b64": "",
            },
            "response": {"status": 200, "headers": [], "body_b64": ""},
        }
        rc, out = self.run_io(b.guest.path, frame, pid=os.getpid())
        self.assertEqual((rc, json.loads(out)), ("ok", {"ok": True}))
        rc, _ = self.run_io(
            b.guest.path, frame, pid=os.getpid() + 1
        )  # the broker pid named in the env must hold it
        self.assertEqual(rc, "broker-identity")
        assert b.recorder is not None
        self.assertEqual(b.recorder.summary()["entries"], 1)

    def test_impostor_gets_nothing(
        self,
    ) -> None:  # finding 9: a stale path held by someone else receives zero bytes
        got = []
        s = socket.socket(socket.AF_UNIX)
        s.bind(os.path.join(self.w, "imp.sock"))
        s.listen(1)
        acceptor = threading.Thread(
            target=lambda: got.append(s.accept()[0].recv(100)), daemon=True
        )
        acceptor.start()
        rc, _ = self.run_io(
            os.path.join(self.w, "imp.sock"), {"op": "replay"}, uid=os.getuid() + 1
        )
        self.assertEqual(rc, "broker-identity")
        # The client connected and closed without a byte, so the impostor's recv ends with b"". Wait for the thread, not for
        # 0.2 s: a thread that had not run yet on a busy box left `got` empty ("[] != [b'']").
        acceptor.join(30)
        self.assertEqual(got, [b""])
        s.close()

    def test_refusal_timeout_and_reply_cap(self) -> None:
        b = N.Broker(
            "record",
            N.tape_path(os.path.join(self.w, "t"), "x"),
            os.path.join(self.w, "c"),
            guest_parent=self.w,
            device_cgroup="/elsewhere.slice",
        ).start()
        self.addCleanup(b.shutdown)
        rc, out = self.run_io(b.guest.path, {"op": "uncovered", "what": "x"})
        # The broker closes unauthorized connections before reading the request.
        # The client can observe that close while sending or while waiting for a reply.
        self.assertIn(rc, ("send", "refused"))
        self.assertEqual(out, b"")
        self.assertEqual(b.refused, {"peer-device": 1})
        silent = socket.socket(socket.AF_UNIX)
        silent.bind(os.path.join(self.w, "silent.sock"))
        silent.listen(1)
        rc, _ = self.run_io(
            os.path.join(self.w, "silent.sock"), {"op": "x"}, timeout_ms=300
        )
        self.assertEqual(rc, "timeout")
        silent.close()
        big = socket.socket(socket.AF_UNIX)
        big.bind(os.path.join(self.w, "big.sock"))
        big.listen(1)

        def serve() -> None:
            c, _ = big.accept()
            with c:
                # The request header and payload can arrive in separate reads.
                N.recv_frame(c, 1 << 16, time.monotonic() + 5)
                c.sendall((1 << 20).to_bytes(4, "big") + b"x" * 10)

        threading.Thread(target=serve, daemon=True).start()
        rc, _ = self.run_io(
            os.path.join(self.w, "big.sock"), {"op": "x"}, max_reply=1000
        )
        self.assertEqual(rc, "reply-too-large")
        big.close()
        rc, _ = self.run_io("/" + "p" * 120, {"op": "x"})
        self.assertEqual(rc, "args")


if __name__ == "__main__":
    unittest.main()
