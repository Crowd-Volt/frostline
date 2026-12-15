"""A store file the installer replaces while the account's namespace lives (its derive writes a new machine.json) is mounted again.

The namespace's file bind kept the old, unlinked file, and no device tree can bind an unlinked file (ENOENT): every later launch
was refused with "bind /var/lib/frostline/machine.json: No such file or directory" until the core restarted (lab 4, .39, 12-14).
The namespace steps (fork, join, mount) are stand-ins here; the inode comparison runs on real files."""

import contextlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_nsd as N  # noqa: E402


class Exited(Exception):
    def __init__(self, status: int) -> None:
        self.status = status


class StoreFileRefresh(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        self.store, self.view = t / "store", t / "ns-state"
        self.store.mkdir()
        self.view.mkdir()
        (self.store / "machine.json").write_text('{"v": 1}')
        os.link(
            self.store / "machine.json", self.view / "machine.json"
        )  # the namespace's bind: the same file
        self.rec = {
            "kit": N.KIT,
            "parts": ["derived", "machine.json"],
            "real_state": str(self.view),
        }
        self.attached: list[str] = []
        self.rundir = t / "run"
        os.makedirs(self.rundir / "1000")
        self.order: list[str] = []
        self.fail_attach = False
        self.stacked = True
        self.written: list[dict[str, Any]] = []

    def refresh(self, child: bool) -> int:
        """child=False: the service's side, with the real walk helpers (the stat and the mount step run in real children, with the
        stand-ins below); child=True: the mount step itself, run here so what it attached can be read."""
        parts = [
            ("derived", str(self.store)),
            ("machine.json", str(self.store / "machine.json")),
        ]

        def attach(src: str, tfd: int, beneath: bool = False) -> None:
            if self.fail_attach:
                raise N.Refused("move_mount: test")
            self.attached.append(src)
            self.order.append("attach beneath" if beneath else "attach")

        def detach(fd: int) -> None:
            os.close(fd)
            self.order.append("detach")

        def exit_(status: int) -> None:
            raise Exited(status)

        with contextlib.ExitStack() as p:
            for name, kw in (
                ("read_record", {"return_value": self.rec}),
                ("store_root", {"return_value": str(self.store)}),
                ("holder_of", {"return_value": os.getpid()}),
                ("mountinfo_rows", {"return_value": []}),
                ("store_view", {"return_value": str(self.store)}),
                ("store_parts", {"return_value": parts}),
                ("join_ns", {}),
                ("become", {}),
                (
                    "pin_below",
                    {"side_effect": lambda *a, **k: os.open(os.devnull, os.O_RDONLY)},
                ),
                ("attach_clone", {"side_effect": attach}),
                ("detach_pinned", {"side_effect": detach}),
                ("mount_root", {"side_effect": lambda fd, parent: self.stacked}),
                (
                    "write_record",
                    {"side_effect": lambda uid, rec: self.written.append(rec)},
                ),
            ):
                stub: dict[str, Any] = dict(kw)
                p.enter_context(mock.patch.object(N, name, **stub))
            prepare = p.enter_context(mock.patch.object(N, "prepare_as_account"))
            p.enter_context(mock.patch.object(N, "STATE_TARGET", str(self.view)))
            p.enter_context(mock.patch.object(N.proto, "RUN_DIR", str(self.rundir)))
            if child:
                p.enter_context(
                    mock.patch.multiple(
                        N,
                        walk_fork=lambda uid: 0,
                        same_file_bounded=lambda a, b, *_: N.same_file(a, b),
                        drop_inherited=lambda *_: None,
                    )
                )
                p.enter_context(mock.patch.object(N.os, "_exit", side_effect=exit_))
            try:
                got = N.refresh_ns(1000, 1000, "user")
            except Exited as e:
                got = -1 if e.status == 0 else -2
            self.prepare_calls = prepare.call_args_list
        return got

    def replace_in_store(self) -> None:
        tmp = self.store / ".machine.json.new"
        tmp.write_text('{"v": 2}')
        os.replace(
            tmp, self.store / "machine.json"
        )  # as setup writes it: a new file renamed over the old

    def test_a_namespace_that_shows_the_store_file_is_left_as_it_is(self) -> None:
        self.assertEqual(self.refresh(child=False), 0)
        self.assertEqual(self.attached, [])

    def test_a_replaced_store_file_is_mounted_again_on_top(self) -> None:
        self.replace_in_store()
        self.assertEqual(self.refresh(child=False), 1)
        self.assertEqual(self.prepare_calls, [])  # its mount point is there already
        self.assertEqual(self.written[-1]["parts"], ["derived", "machine.json"])
        self.refresh(child=True)
        self.assertEqual(self.attached, [str(self.store / "machine.json")])
        # no mount goes on the unlinked file (move_mount: ENOENT, lab 5): the new file goes beneath the stale bind, then it is detached
        self.assertEqual(self.order, ["attach beneath", "detach"])

    def test_a_bare_mount_point_gets_a_plain_attach(self) -> None:
        self.replace_in_store()
        self.stacked = False  # the account detached its bind: nothing to go beneath, nothing to detach
        self.refresh(child=True)
        self.assertEqual(self.order, ["attach"])

    def test_an_attach_that_fails_leaves_the_stale_bind_and_is_refused(self) -> None:
        self.replace_in_store()
        self.fail_attach = True
        self.assertEqual(self.refresh(child=True), -2)  # the child exits 1
        self.assertEqual(
            self.order, []
        )  # nothing detached: launches stay refused, never bind the bare mount point
        with self.assertRaises(N.Refused):  # the real mount step fails: refused
            self.refresh(child=False)

    def test_a_link_in_the_namespace_is_never_followed(self) -> None:
        (self.view / "machine.json").unlink()
        (self.view / "machine.json").symlink_to(self.store / "machine.json")
        self.assertFalse(
            N.same_file(
                str(self.store / "machine.json"), str(self.view / "machine.json")
            )
        )
        self.assertEqual(
            self.refresh(child=False), 1
        )  # the store's file goes on top of it

    def test_one_file_is_one_file(self) -> None:
        a = Path(self.tmp.name) / "a"
        a.write_text("x")
        self.assertTrue(N.same_file(str(a), str(a)))
        self.assertFalse(N.same_file(str(a), str(self.store / "machine.json")))
        self.assertFalse(N.same_file(str(a), str(Path(self.tmp.name) / "missing")))


if __name__ == "__main__":
    unittest.main()


class TheInstallersAttachHealsTheLiveNamespace(unittest.TestCase):
    """The real call path: the installer's `frostline_store.py attach`, right after the build that wrote a new machine.json, asks
    `ns.refresh` as root for the account (op_refresh). A device launch is a spawn and never refreshes (MEASURED lab 4, 12-15: a
    swap with no attach after it left every launch refused). The record is shaped as the lab's: fixed parts, the file, keyed parts."""

    V, D = "a" * 64, "b" * 64

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        self.store, self.own, self.ns, self.rundir = (
            t / "store",
            t / "own",
            t / "ns",
            t / "run",
        )
        for d in ("cache/runtimes", "derived"):
            (self.store / d).mkdir(parents=True)
        for d in (f"protected/views/{self.V}", f"protected/dyld/{self.D}"):
            (self.own / d).mkdir(parents=True)
        self.ns.mkdir()
        (self.store / "machine.json").write_text('{"v": 1}')
        os.link(
            self.store / "machine.json", self.ns / "machine.json"
        )  # the namespace's file bind
        self.rec = {
            "kit": N.KIT,
            "holder": os.getpid(),
            "real_state": str(self.ns),
            "parts": [
                "cache/runtimes",
                "derived",
                "machine.json",
                f"protected/views/{self.V}",
                f"protected/dyld/{self.D}",
            ],
        }
        self.attached: list[str] = []

    def ask(self, child: bool) -> object:
        def view(root: str, uid: int, rows: object = None, own: bool = False) -> str:
            return str(self.own if own else self.store)

        def exit_(status: int) -> None:
            raise Exited(status)

        with contextlib.ExitStack() as patches:
            patches.enter_context(
                mock.patch.object(N.proto, "RUN_DIR", str(self.rundir))
            )
            patches.enter_context(
                mock.patch.object(
                    N,
                    "make_account_dir",
                    side_effect=lambda uid: os.makedirs(
                        N.account_dir(uid), exist_ok=True
                    ),
                )
            )
            patches.enter_context(
                mock.patch.object(
                    N.pwd,
                    "getpwuid",
                    return_value=mock.Mock(pw_gid=1000, pw_name="user"),
                )
            )
            patches.enter_context(
                mock.patch.object(N, "read_record", return_value=self.rec)
            )
            patches.enter_context(mock.patch.object(N, "write_record"))
            patches.enter_context(
                mock.patch.object(N, "store_root", return_value=str(self.store))
            )
            patches.enter_context(
                mock.patch.object(N, "holder_of", return_value=os.getpid())
            )
            patches.enter_context(mock.patch.object(N, "STATE_TARGET", str(self.ns)))
            patches.enter_context(
                mock.patch.object(N, "mountinfo_rows", return_value=[])
            )
            patches.enter_context(mock.patch.object(N, "store_view", side_effect=view))
            patches.enter_context(mock.patch.object(N, "prepare_as_account"))
            patches.enter_context(mock.patch.object(N, "join_ns"))
            patches.enter_context(mock.patch.object(N, "become"))
            patches.enter_context(
                mock.patch.object(
                    N,
                    "pin_below",
                    side_effect=lambda *a, **k: os.open(os.devnull, os.O_RDONLY),
                )
            )
            patches.enter_context(
                mock.patch.object(
                    N,
                    "attach_clone",
                    side_effect=lambda src, tfd, beneath=False: self.attached.append(
                        src
                    ),
                )
            )
            patches.enter_context(
                mock.patch.object(N, "detach_pinned", side_effect=os.close)
            )
            patches.enter_context(mock.patch.object(N, "mount_root", return_value=True))
            if child:  # the mount step, here; else the real walk helpers fork it (and the stat) for real
                patches.enter_context(
                    mock.patch.multiple(
                        N,
                        walk_fork=lambda uid: 0,
                        same_file_bounded=lambda a, b, *_: N.same_file(a, b),
                        drop_inherited=lambda *_: None,
                    )
                )
                patches.enter_context(
                    mock.patch.object(N.os, "_exit", side_effect=exit_)
                )
            try:
                return N.op_refresh(mock.Mock(), N.Peer(1, 0, 0, -1), {"uid": 1000}, [])
            except Exited as e:
                return e.status

    def test_after_the_build_the_new_machine_json_goes_on_top(self) -> None:
        tmp = self.store / ".machine.json.new"
        tmp.write_text('{"v": 2}')
        os.replace(tmp, self.store / "machine.json")
        self.assertEqual(self.ask(child=False), {"ok": True, "mounted": 1})
        self.assertEqual(self.ask(child=True), 0)
        self.assertEqual(self.attached, [str(self.store / "machine.json")])

    def test_an_attach_with_nothing_new_mounts_nothing(self) -> None:
        self.assertEqual(self.ask(child=False), {"ok": True, "mounted": 0})
        self.assertEqual(self.attached, [])


class TheSwapOnARealKernel(unittest.TestCase):
    """The real syscalls, in a user and mount namespace of the test's own: a file bound over a mount point, the store's file
    renamed over (the bind now holds an unlinked file), then the refresh's swap. Skipped where unprivileged namespaces are not
    allowed."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(
            tmp.cleanup
        )  # the namespace's mounts end with its child; the files are the test's own
        self.tmp = Path(tmp.name)

    def run_in_ns(self, step: str) -> str:
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(r)
            out = "error"
            try:
                out = self.child(step)
            except BaseException as e:  # noqa: BLE001
                out = f"error {type(e).__name__}: {e}"
            finally:
                os.write(w, out.encode()[:4000])
                os._exit(0)
        os.close(w)
        with os.fdopen(r, "rb") as f:
            got = f.read().decode()
        os.waitpid(pid, 0)
        return got

    def child(self, step: str) -> str:
        uid, gid = os.getuid(), os.getgid()
        try:
            os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS)
        except OSError as e:
            return f"skip {e.strerror}"
        Path("/proc/self/setgroups").write_text("deny")
        Path("/proc/self/uid_map").write_text(f"0 {uid} 1")
        Path("/proc/self/gid_map").write_text(f"0 {gid} 1")
        N.mount(
            None, "/", None, 0x40000 | 0x4000, None
        )  # MS_PRIVATE | MS_REC: nothing leaves this namespace
        t = self.tmp
        store, state = t / "store", t / "state"
        store.mkdir()
        state.mkdir()
        (store / "machine.json").write_text("v1")
        (state / "machine.json").write_text("")  # the account's mount point
        if step != "bare":  # the namespace's bind of the store's file (MS_BIND)
            N.mount(
                str(store / "machine.json"),
                str(state / "machine.json"),
                None,
                0x1000,
                None,
            )
        new = store / ".new"
        new.write_text("v2")
        os.replace(new, store / "machine.json")
        stale = os.stat(state / "machine.json").st_nlink
        tfd = N.pin_below(str(state), "machine.json", want_dir=False)
        src = str(store / ("missing" if step == "fail" else "machine.json"))
        stacked = N.mount_root(tfd, str(state))
        try:
            N.attach_clone(src, tfd, beneath=stacked)
        except N.Refused as e:
            os.close(tfd)
            return f"refused {e}; nlink {os.stat(state / 'machine.json').st_nlink}"
        if stacked:
            N.detach_pinned(tfd)
        else:
            os.close(tfd)
        return f"stale nlink {stale}; now {(state / 'machine.json').read_text()} nlink {os.stat(state / 'machine.json').st_nlink}"

    def test_the_new_file_takes_the_stale_binds_place(self) -> None:
        got = self.run_in_ns("swap")
        if got.startswith("skip"):
            self.skipTest(got)
        self.assertEqual(got, "stale nlink 0; now v2 nlink 1")

    def test_a_bare_mount_point_takes_the_file_by_a_plain_attach(self) -> None:
        got = self.run_in_ns("bare")
        if got.startswith("skip"):
            self.skipTest(got)
        self.assertEqual(got, "stale nlink 1; now v2 nlink 1")

    def test_a_detach_that_fails_is_refused_and_closes_its_descriptor(self) -> None:
        f = self.tmp / "plain"
        f.write_text("")
        fd = os.open(f, os.O_PATH)
        with self.assertRaises(N.Refused):
            N.detach_pinned(
                fd
            )  # not a mount (or no right to unmount): never taken as done
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_a_failed_attach_leaves_the_stale_bind(self) -> None:
        got = self.run_in_ns("fail")
        if got.startswith("skip"):
            self.skipTest(got)
        self.assertTrue(got.startswith("refused open_tree"), got)
        self.assertTrue(
            got.endswith("nlink 0"), got
        )  # the stale bind: launches stay refused


class TheInstallersRefreshSaysWhenItFails(unittest.TestCase):
    """frostline_store.refresh_namespace (the installer's attach) said nothing when nsd refused the refresh (lab 5, 12-15)."""

    def said(self, call: mock.Mock) -> str:
        import io

        import frostline_nsproto
        import frostline_store

        err = io.StringIO()
        with (
            mock.patch.object(frostline_nsproto, "call", call),
            mock.patch.object(sys, "stderr", err),
        ):
            frostline_store.refresh_namespace(1000)
        return err.getvalue()

    def test_a_refused_refresh_is_a_warning_line(self) -> None:
        refused = {"ok": False, "err": "move_mount: No such file or directory"}
        got = self.said(mock.Mock(return_value=refused))
        self.assertIn(
            "uid 1000's live namespace was not refreshed (move_mount: No such file or directory)",
            got,
        )

    def test_an_unreachable_service_is_a_warning_line(self) -> None:
        self.assertIn(
            "was not refreshed", self.said(mock.Mock(side_effect=OSError("no socket")))
        )

    def test_a_refresh_that_worked_says_nothing(self) -> None:
        self.assertEqual(
            self.said(mock.Mock(return_value={"ok": True, "mounted": 1})), ""
        )
