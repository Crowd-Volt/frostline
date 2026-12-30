"""An in-memory frostline-core session store for tests (the core's internal verb _session; DESIGN-lifecycle-go.md section 4).

    with session_store() as store:
        store.put('d1', {'id': 's1', 'state': 'ready'})     # what an `up` records ('@solo' = the solo session)
        F.read_session()                                     # reads it back

It replaces frostline_corecall.core_call for the _session verb for the duration of the block, so the adapter, its supervisor
buffer and every reader in the CLI run unchanged. merge() has the store's exact compare-and-set: one atomic step, no row or
another session id or a differing EXPECT value writes nothing, and stop_by is kept once set."""

import contextlib
import copy
import fcntl
import json
import os
import socket
import struct
import threading
import unittest
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest import mock

import frostline_corecall as U


class FakeSessions:
    def __init__(self) -> None:
        self.docs: dict[str, dict[str, Any]] = {}
        self.boots: dict[str, dict[str, Any]] = {}
        self.runs: dict[
            str, dict[str, Any]
        ] = {}  # the run's own copy of its session record, oldest first
        self.apps: dict[
            str, dict[str, Any]
        ] = {}  # the app registry's records: entry -> {'by': ..., 'launch': ...}
        self.run_copies: list[
            dict[str, str]
        ] = []  # the launches' copies that kept flow runs name
        self.rev: dict[str, int] = {}
        self.calls: list[tuple[str, str | None]] = []
        self.fail = False  # the core does not answer
        self.fail_after: int | None = None  # ... after this many more calls
        self.fail_for = 0  # ... for this many calls, then it is back
        self.refuse: tuple[str, str] | None = (
            None  # (field, code): a write of it is refused
        )

    # With FL_FAKE_SESSIONS set to a file, the store lives in that file (one lock, every call loads and saves it), so a test that
    # runs the CLI in a child process shares it: the child imports this module too.
    @contextlib.contextmanager
    def _shared(self) -> Generator[None]:
        path = os.environ.get("FL_FAKE_SESSIONS")
        if not path:
            yield
            return
        with open(path + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                got = json.loads(Path(path).read_text())
            except (OSError, ValueError):
                got = {}
            self.docs, self.rev, self.boots = (
                got.get("docs", {}),
                got.get("rev", {}),
                got.get("boots", {}),
            )
            self.runs, self.apps = got.get("runs", {}), got.get("apps", {})
            try:
                yield
            finally:
                Path(path).write_text(
                    json.dumps(
                        {
                            "docs": self.docs,
                            "rev": self.rev,
                            "boots": self.boots,
                            "runs": self.runs,
                            "apps": self.apps,
                        }
                    )
                )

    def put(self, device: str, doc: dict[str, Any]) -> None:
        with self._shared():
            self.docs[device] = copy.deepcopy(doc)
            self.rev[device] = self.rev.get(device, 0) + 1

    def get(self, device: str) -> dict[str, Any] | None:
        with self._shared():
            return copy.deepcopy(self.docs.get(device))

    def put_run(self, run: str, doc: dict[str, Any]) -> None:
        """the core's copy of a session record under its run (what RUN/session.json was)"""
        with self._shared():
            self.runs.pop(run, None)
            self.runs[run] = copy.deepcopy(doc)

    def put_app(
        self, entry: str, by: str | None = None, launch: dict[str, Any] | None = None
    ) -> None:
        """a registry app's records (what NAME.added.json and NAME.launch.json were)"""
        with self._shared():
            self.apps[entry] = {"by": by, "launch": copy.deepcopy(launch)}

    def call(
        self,
        verb: str,
        args: dict[str, Any],
        store: str,
        what: str,
        _wait_s: float | None = None,
    ) -> dict[str, Any]:
        with self._shared():
            return self._call(verb, args, store, what)

    def _call(
        self, verb: str, args: dict[str, Any], store: str, what: str
    ) -> dict[str, Any]:
        assert verb == "_session", verb
        action, device = args["action"], str(args.get("device") or "")
        self.calls.append((action, device))
        if self.fail_for:
            self.fail_for -= 1
            raise U.CoreCallError(5, f"{store} (frostline-core) did not answer: test")
        if self.fail or (self.fail_after is not None and self.fail_after <= 0):
            raise U.CoreCallError(5, f"{store} (frostline-core) did not answer: test")
        if self.fail_after is not None:
            self.fail_after -= 1
        arg = {
            k: json.loads(v)
            for k, v in args.items()
            if k in ("doc", "fields", "expect")
        }
        if self.refuse and self.refuse[0] in arg.get("doc", {}):
            e = U.CoreCallError(5, f"{store} refused {what}: {self.refuse[1]}")
            e.wire_code = self.refuse[1]
            raise e
        if action == "get":
            return {
                "doc": copy.deepcopy(self.docs.get(device)),
                "rev": self.rev.get(device, 0),
            }
        if action == "wait":  # the real one waits; here nobody else writes meanwhile
            return {
                "doc": copy.deepcopy(self.docs.get(device)),
                "rev": self.rev.get(device, 0),
            }
        if action == "put":
            self.docs[device] = copy.deepcopy(arg["doc"])
            self.rev[device] = self.rev.get(device, 0) + 1
            return {"wrote": True, "rev": self.rev[device]}
        if action == "merge":
            cur, doc = self.docs.get(device), arg["doc"]
            if (
                cur is None
                or cur.get("id") != doc.get("id")
                or any(cur.get(k) != v for k, v in (arg.get("expect") or {}).items())
            ):
                return {"wrote": False}
            # the one rule of domain/lifecycle the CLI's own handling depends on: a finished session is frozen
            if (
                "state" in arg["fields"]
                and cur.get("state") in ("ended", "failed")
                and doc.get("state") != cur.get("state")
            ):
                e = U.CoreCallError(5, f"{store} refused {what}: illegal transition")
                e.wire_code = "stale_session"
                raise e
            cur.update(
                {
                    k: doc[k]
                    for k in arg["fields"]
                    if k in doc and (k != "stop_by" or cur.get(k) is None)
                }
            )
            self.rev[device] += 1
            return {"wrote": True, "rev": self.rev[device]}
        if action in ("list", "live"):
            keep = {
                k: d
                for k, d in self.docs.items()
                if action == "list" or d.get("state") not in ("ended", "failed")
            }
            return {"sessions": copy.deepcopy(keep)}
        if action == "boot-put":
            self.boots[device] = arg["doc"]
            return {"wrote": True}
        if action == "boot-get":
            return {"doc": self.boots.get(device)}
        if action == "run-get":
            return {"doc": copy.deepcopy(self.runs.get(device))}
        if action == "run-recent":
            newest = list(self.runs.items())[::-1][: int(device)]
            return {"runs": [{"run": r, "doc": copy.deepcopy(d)} for r, d in newest]}
        if action == "app-list":
            return {"apps": copy.deepcopy(self.apps)}
        if action == "run-copies":
            return {"copies": copy.deepcopy(self.run_copies)}
        if action == "app-launch-put":
            rec = self.apps.setdefault(device, {"by": None, "launch": None})
            rec["launch"] = copy.deepcopy(arg.get("doc"))
            return {"wrote": True}
        raise U.CoreCallError(5, f"{store} refused {what}: unknown action")


@contextlib.contextmanager
def session_store(store: FakeSessions | None = None) -> Generator[FakeSessions]:
    store = store or FakeSessions()
    with mock.patch.object(U, "core_call", store.call):
        yield store


# A test file that builds its device trees on disk imports this module as SSF: every test of the process then runs against one
# store that is emptied before each test; SSF.put / SSF.get take the device folder a session.json used to live in.
class CoreSocket:
    """frostline-core's socket, for the `_session` verb only (wire v1: 4-byte length + JSON frames; one call, an `exit` frame back).
    A child process that cannot import this module (the Go resident worker) names the path as `core_socket` in its record."""

    def __init__(self, path: str, store: FakeSessions | None = None) -> None:
        self.path, self.store = path, store or STORE
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(path)
        self.server.listen(16)
        threading.Thread(target=self._serve, daemon=True).start()

    @staticmethod
    def _read(conn: socket.socket, n: int) -> bytes:
        out = b""
        while len(out) < n:
            chunk = conn.recv(n - len(out))
            if not chunk:
                raise OSError("closed")
            out += chunk
        return out

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn: socket.socket) -> None:
        with conn:
            try:
                call = json.loads(
                    self._read(conn, struct.unpack(">I", self._read(conn, 4))[0])
                )
                args = call["args"]
                try:
                    exit_frame = {
                        "t": "exit",
                        "code": 0,
                        "result": self.store.call(
                            call["verb"], args, "the session store", args["action"]
                        ),
                    }
                except U.CoreCallError as e:
                    exit_frame = {"t": "exit", "code": 20, "error": {"message": str(e)}}
                body = json.dumps(exit_frame).encode()
                conn.sendall(struct.pack(">I", len(body)) + body)
            except (OSError, ValueError, KeyError):
                pass

    def close(self) -> None:
        self.server.close()
        with contextlib.suppress(OSError):
            os.unlink(self.path)


STORE = FakeSessions()
_core_call = U.core_call
_installed = False


def _dispatch(
    verb: str,
    args: dict[str, Any],
    store: str,
    what: str,
    wait_s: float | None = None,
) -> dict[str, Any]:
    return (
        STORE.call(verb, args, store, what, wait_s)
        if verb == "_session"
        else _core_call(verb, args, store, what, wait_s)
    )


@contextlib.contextmanager
def real_core_call() -> Generator[None, None, None]:
    """frostline_corecall.core_call as it is, for the block: a test of the call itself (install() keeps the fake in front of it
    for the life of the process, once any module of the run imported this one)"""
    with mock.patch.object(U, "core_call", _core_call):
        yield


def install() -> None:
    global _installed
    if _installed:
        return
    _installed = True
    mock.patch.object(
        U, "core_call", _dispatch
    ).start()  # for the life of the test process
    run = unittest.TestCase.run

    def run_clean(
        self: unittest.TestCase, result: unittest.TestResult | None = None
    ) -> unittest.TestResult | None:
        STORE.__init__()
        return run(self, result)

    unittest.TestCase.run = run_clean  # type: ignore[method-assign]


def key_of(folder: str | os.PathLike[str]) -> str:
    """the store key of the device folder (devices/NAME) or the solo folder a session.json sat in"""
    p = Path(str(folder))
    if p.name == "session.json":
        p = p.parent
    return p.name if p.parent.name == "devices" else "@solo"


def put(folder: str | os.PathLike[str], doc: dict[str, Any]) -> None:
    STORE.put(key_of(folder), doc)


def drop(folder: str | os.PathLike[str]) -> None:
    with STORE._shared():
        STORE.docs.pop(key_of(folder), None)


def get(folder: str | os.PathLike[str]) -> dict[str, Any]:
    return STORE.get(key_of(folder)) or {}


install()


def put_run(run: str | os.PathLike[str], doc: dict[str, Any]) -> None:
    STORE.put_run(Path(str(run)).name, doc)


def put_app(
    entry: str, by: str | None = None, launch: dict[str, Any] | None = None
) -> None:
    STORE.put_app(entry, by, launch)
