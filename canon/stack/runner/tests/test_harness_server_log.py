"""darlingserver's log and the server-death tails in the arm-hello harness (runtime/arm-hello/hello.py), and run.py's patch of
the harness's frozen copy. The harness makes server.log by its folder fd (a linked folder or a name the app left there is refused,
never written through) and tails a log only when it is a regular file with one link, at most its cap from the end. run.py patches the
frozen copy's Server start only while that start is the one it replaces, and says so loudly otherwise."""

import ast
import contextlib
import hashlib
import importlib.util
import os
import sys
import tempfile
import threading
import unittest
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Protocol
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
# class Server of runtime/arm-hello/hello.py at 015d75f57 (blob e5edb78d4f), the harness copy kits run (tool/015d75f57f53),
# kept as a file: the public history has no commit 015d75f57, and a shallow clone none either
FROZEN_SERVER = Path(__file__).resolve().parent / "fixtures" / "hello-015d75f57f53-server.py.frozen"
FROZEN_SERVER_SHA256 = "8116374dbe6f316585813631fd6f8aee4e223da7278cf670173f7c81875f6ae1"


def load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hello: Any = load("harness_hello_server_log", ROOT / "runtime/arm-hello/hello.py")
runner: Any = load(
    "provider_runner_server_log", ROOT / "runtime/app-runner/run.py"
)
CANARY = b"# canary: an account file outside the run\n"


def finishes(fn: Callable[[], Any], timeout: float = 5.0) -> tuple[bool, Any]:
    """(finished within TIMEOUT, its result): a reader that waits on a FIFO does not finish; what FN raised is raised here"""
    box: dict[str, Any] = {}

    def call() -> None:
        try:
            box["r"] = fn()
        except BaseException as e:  # a failed assertion in the thread fails the test
            box["e"] = e

    t = threading.Thread(target=call, daemon=True)
    t.start()
    t.join(timeout)
    if "e" in box:
        raise box["e"]
    return not t.is_alive(), box.get("r")


class Started(Protocol):
    """the harness's Server: a context manager that starts darlingserver"""

    def __enter__(self) -> object: ...

    def __exit__(self, *exc: object) -> object: ...


class Tree(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.run_dir = base / "r"
        self.prefix = self.run_dir / "p"
        self.prefix.mkdir(parents=True)
        self.home = base / "home"
        self.home.mkdir()
        self.canary = self.home / "canary"
        self.canary.write_bytes(CANARY)

    def plant(self, what: str, path: Path) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        if what == "link":
            os.symlink(self.canary, path)
        elif what == "fifo":
            os.mkfifo(path)
        elif what == "hard link":
            os.link(self.canary, path)
        else:
            with open(path, "xb") as f:
                f.truncate(1 << 40)


class HarnessServerLog(Tree):
    def server(self, exec_dir: Path) -> "Started":
        sock = self.prefix / hello.SOCKET
        sock.parent.mkdir(parents=True, exist_ok=True)
        code = 'import sys, time; print("darlingserver up", flush=True); open(sys.argv[1], "w").close(); time.sleep(30)'
        srv = hello.Server.__new__(hello.Server)
        srv.exec_dir, srv.prefix = str(exec_dir), str(self.prefix)
        srv.argv = [sys.executable, "-I", "-S", "-c", code, str(sock)]
        return srv

    def test_a_plain_start_writes_its_log(self) -> None:
        srv = self.server(self.run_dir)
        with srv:
            pass
        self.assertEqual(
            (self.run_dir / "server.log").read_bytes(), b"darlingserver up\n"
        )

    def test_a_name_the_guest_left_is_never_opened(self) -> None:
        for what in ("link", "fifo"):
            with self.subTest(what=what):
                self.plant(what, self.run_dir / "server.log")
                done, _ = finishes(
                    lambda: self.assertRaises(
                        FileExistsError, self.server(self.run_dir).__enter__
                    )
                )
                self.assertTrue(done)
                self.assertEqual(self.canary.read_bytes(), CANARY)

    def test_a_linked_exec_dir_is_refused(self) -> None:
        host = self.home / "host"
        host.mkdir()
        os.symlink(host, self.run_dir / "server-g2")
        with self.assertRaises(OSError):
            self.server(self.run_dir / "server-g2").__enter__()
        self.assertEqual(os.listdir(host), [])


class HarnessTail(Tree):
    def setUp(self) -> None:
        super().setUp()
        self.log = self.prefix / "dserver.log"

    def test_a_plain_log_keeps_its_last_lines(self) -> None:
        self.log.write_bytes(b"".join(b"line %d\n" % i for i in range(100)))
        self.assertEqual(
            hello._tail_lines(str(self.prefix), self.log.name), [f"line {i}" for i in range(60, 100)]
        )

    def test_a_link_fifo_or_hard_link_gives_no_tail(self) -> None:
        for what in ("link", "fifo", "hard link"):
            with self.subTest(what=what):
                self.plant(what, self.log)
                self.assertEqual(
                    finishes(lambda: hello._tail_lines(str(self.prefix), self.log.name)), (True, None)
                )

    def test_a_sparse_log_is_read_at_its_end_only(self) -> None:
        self.plant("sparse", self.log)
        done, tail = finishes(lambda: hello._tail_lines(str(self.prefix), self.log.name))
        self.assertTrue(done)
        self.assertLessEqual(sum(map(len, tail)), 16384)


def harness_with(
    case: unittest.TestCase, server_source: str, refused: bool = True
) -> ModuleType:
    """a module with SERVER_SOURCE (a harness's class Server) and the names its start uses, loaded from a file (inspect reads it)"""
    d = tempfile.TemporaryDirectory()
    case.addCleanup(d.cleanup)
    path = Path(d.name) / "harness_server.py"
    head = "import os, subprocess, time\nSOCKET = 'var/run/darlingserver.sock'\n"
    path.write_text(
        head
        + ("class Refused(Exception):\n    pass\n" if refused else "")
        + server_source
    )
    return load("harness_server", path)


def server_class(source: str) -> str:
    node = next(
        n
        for n in ast.parse(source).body
        if isinstance(n, ast.ClassDef) and n.name == "Server"
    )
    return (ast.get_source_segment(source, node) or "") + "\n"


class FrozenCopyShape(unittest.TestCase):
    def frozen_server(self) -> str:
        text = FROZEN_SERVER.read_text()  # a missing file is an error: these tests tie the patch to the real frozen bytes, never skip
        if hashlib.sha256(text.encode()).hexdigest() != FROZEN_SERVER_SHA256:
            self.fail(f"{FROZEN_SERVER.name} is not the frozen copy's Server class (its sha256 changed)")
        return text

    def test_a_changed_fixture_fails_not_skips(self) -> None:
        caught = "returned"
        with mock.patch(__name__ + ".FROZEN_SERVER_SHA256", "0" * 64):
            try:
                self.frozen_server()
            except self.failureException as e:
                caught = str(e)
            except unittest.SkipTest:
                caught = "skipped"
        self.assertIn("is not the frozen copy's Server class", caught)

    def test_the_real_frozen_copy_is_patched(self) -> None:
        h = harness_with(self, self.frozen_server())
        original = h.Server.__enter__
        runner.guest_server_patch(h, Path("/nonexistent-anchor"), None)
        self.assertIsNot(h.Server.__enter__, original)

    def test_a_changed_frozen_copy_is_refused_loudly(self) -> None:
        frozen = self.frozen_server()
        changed = {
            "another start": harness_with(
                self,
                frozen.replace(
                    'open(os.path.join(self.exec_dir, "server.log"), "xb")',
                    'open(os.path.join(self.exec_dir, "server.log"), "ab")',
                ),
            ),
            "no Refused": harness_with(self, frozen, refused=False),
        }
        for what, h in changed.items():
            with self.subTest(what=what):
                original = h.Server.__enter__
                with self.assertRaises(RuntimeError) as caught:
                    runner.guest_server_patch(h, Path("/nonexistent-anchor"), None)
                self.assertIn(
                    "delete guest_server_enter and this patch in the same change",
                    str(caught.exception),
                )
                self.assertIs(h.Server.__enter__, original)

    def test_the_trees_guarded_start_is_kept(self) -> None:
        # a tree seal's kit ships the tree's harness (runtime/arm-hello/hello.py), which makes server.log by the folder fd
        # itself: the runner keeps that start (guest-door's ruling: no second guard over a guarded create), and still sets
        # darlingserver's soft RLIMIT_NOFILE (lab 3 r9, 12-15: the patch refused this harness and no tree kit could launch)
        h = harness_with(
            self, server_class((ROOT / "runtime/arm-hello/hello.py").read_text())
        )
        original, init = h.Server.__enter__, h.Server.__init__
        runner.guest_server_patch(h, Path("/nonexistent-anchor"), 4096)
        self.assertIs(h.Server.__enter__, original)
        self.assertIsNot(h.Server.__init__, init)
        self.assertTrue(h.Server.__enter__.guest_guarded)
        with mock.patch.object(runner, "darlingserver_nofile_argv", lambda argv, soft: argv + ["nofile=%d" % soft]):
            h.limits, h.SERVER = list, "darlingserver"   # the names the tree's Server.__init__ reads
            srv = runner.guarded_server(h, "/x", {"artifacts": {"darlingserver": {"path": "/ds"}}}, "/p")
        self.assertEqual(srv.argv[-1], "nofile=4096")

    def test_the_patched_start_uses_the_guarded_log(self) -> None:
        h = harness_with(self, self.frozen_server())
        runner.guest_server_patch(h, Path("/anchor"), None)
        seen = []
        with mock.patch.object(
            runner,
            "guest_server_enter",
            lambda srv, anchor, mod: seen.append((anchor, mod)) or srv,
        ):
            srv = SimpleNamespace()
            h.Server.__enter__(srv)
        self.assertEqual(seen, [(Path("/anchor"), h)])


if __name__ == "__main__":
    unittest.main()
