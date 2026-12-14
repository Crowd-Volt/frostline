"""A device tree's state folder shows only the entries it is given (frostline_nsguard.confine_state), on the real kernel, in a user
and mount namespace the test makes; nothing outside the test's own folder is touched."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

SCRIPT = Path(__file__).resolve()
HELPER = SCRIPT.parents[1] / "frostline_nsguard.py"
spec = importlib.util.spec_from_file_location("frostline_test_nsguard_state", HELPER)
assert spec is not None and spec.loader is not None
ng = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ng)

UNSHARE = [
    "unshare",
    "--user",
    "--map-root-user",
    "--mount",
    "--propagation",
    "private",
]


class ConfineState(unittest.TestCase):
    def test_only_the_given_entries_show_and_later_mounts_under_them_arrive(
        self,
    ) -> None:
        if subprocess.run(
            [*UNSHARE, "true"], capture_output=True, timeout=5
        ).returncode:
            self.skipTest("unprivileged mount namespaces are unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            res = subprocess.run(
                [*UNSHARE, sys.executable, "-B", str(SCRIPT), tmp],
                capture_output=True,
                text=True,
                timeout=30,
            )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        got = json.loads(res.stdout)
        self.assertEqual(
            got["root"],
            [
                "appdata",
                "cache",
                "core-io",
                "dn-a",
                "dn-spare",
                "flmsl",
                "frostline-apps",
                "machine.json",
                "protected",
                "secrets",
            ],
        )
        self.assertEqual(
            got["apps"], ["app-a"]
        )  # the device's own view of the staged apps, its entry shown after start
        self.assertEqual(got["app_bytes"], "A")
        self.assertEqual(
            got["refusals"],
            {"in_bound": "refused", "cover_ours": "refused", "planted_link": "refused"},
        )
        # a link planted in a shared folder does not move the device's own entry onto a folder outside the state
        self.assertFalse(got["outside_mounted"])
        self.assertEqual(got["pages"], ["ra.page"])  # another run's page is covered
        self.assertEqual(got["page_shared"], "ra2")
        self.assertEqual(got["ids"], ["a"])
        self.assertEqual(
            got["req"], []
        )  # the device's own request folder over the shared one
        self.assertTrue(got["build_moved"])
        self.assertTrue(got["spare_plain"])
        self.assertEqual(got["appdata"], ["a"])
        self.assertEqual(
            got["absent"],
            {"dn-b": True, "dn-c": True, "appdata/b": True, "cache/other": True},
        )
        self.assertEqual(got["machine"], "m1")
        self.assertTrue(
            got["late_mount"]
        )  # mounted in the outer namespace after the confinement
        self.assertEqual(got["own_write"], "ok")
        self.assertEqual(got["root_write"], "EROFS")
        self.assertEqual(got["nested_write"], "EROFS")
        self.assertEqual(got["core_io_masks"], 1)
        self.assertEqual(
            got["outer_root"],
            [
                "appdata",
                "cache",
                "core-io",
                "dn-a",
                "dn-b",
                "dn-c",
                "flmsl",
                "frostline-apps",
                "machine.json",
                "protected",
                "secrets",
            ],
        )
        self.assertEqual(got["outer_page"], "ra2")
        self.assertEqual(
            got["outer_secrets"], []
        )  # the payload read in the tree is gone from the disk
        self.assertEqual(
            got["owned"],
            {n: [True, "0o700"] for n in ("", "appdata", "protected/time-pages")},
        )

    def test_a_tree_shown_one_store_reaches_that_store_only(self) -> None:
        """a device's tree is shown only its app's own saved data: of appdata/d1 the store com.a (its own caches in it), its
        lock file and the device's Indium cache; another app's store and caches on the same device are not there"""
        if subprocess.run(
            [*UNSHARE, "true"], capture_output=True, timeout=5
        ).returncode:
            self.skipTest("unprivileged mount namespaces are unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            res = subprocess.run(
                [*UNSHARE, sys.executable, "-B", str(SCRIPT), tmp, "store"],
                capture_output=True,
                text=True,
                timeout=30,
            )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        got = json.loads(res.stdout)
        self.assertEqual(
            got["shown"], [0, 0, 0, 2]
        )  # the old device-wide geo folder is never shown
        self.assertEqual(got["appdata"], ["d1"])
        self.assertEqual(
            got["device"],
            [".com.a.lock", ".frostline-indium", "com.a"],
        )
        self.assertEqual(
            got["other"],
            {
                "stat": "ENOENT",
                "open": "ENOENT",
                "list": "ENOENT",
                "lock": "ENOENT",
                "caches": "ENOENT",
            },
        )
        self.assertEqual(got["own"], {"read": "A", "write": "ok", "lock": "ok"})
        self.assertEqual(got["caches"], ["a", "ok", "ok"])
        # a claim's store, shown after the tree started
        self.assertEqual(got["late"], "L")
        # the writes are the store's and the caches' own
        self.assertEqual(got["outer"], ["x", "g", "i"])
        self.assertEqual(got["old_geo"], "kept as it was")

    def test_a_missing_required_entry_refuses_and_a_link_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "real").mkdir()
            (state / "link").symlink_to("real")
            with self.assertRaises(ng.Refused):
                ng.open_entry(str(state), ("link",), "dir", os.getuid())
            self.assertIsNone(ng.open_entry(str(state), ("gone",), "dir", os.getuid()))
            with self.assertRaises(ng.Refused):
                ng.open_entry(str(state), ("real",), "file", os.getuid())
            with self.assertRaises(ng.Refused):
                ng.open_entry(str(state), ("real",), "dir", os.getuid() + 1)
            with self.assertRaises(ng.Refused):
                ng.confine_state(
                    ng.libc(), str(state), os.getuid(), [("dir", ("gone",), True)]
                )


def probe(tmp: str) -> None:
    lc = ng.libc()
    state = os.path.join(tmp, "state")
    os.mkdir(state)
    ng.check_errno(
        lc.mount(b"outer", state.encode(), b"tmpfs", 0, b"mode=0755"), "outer state"
    )
    ng.check_errno(
        lc.mount(b"none", state.encode(), None, ng.MS_REC | (1 << 20), None),
        "make shared",
    )  # MS_SHARED
    for d in (
        "dn-a/p",
        "dn-a/v/apps",
        "dn-b/p",
        "appdata/a",
        "appdata/b",
        "cache/runtimes",
        "cache/other",
        "core-io",
        "frostline-apps/app-a",
        "frostline-apps/app-b",
        "protected/views/v1",
        "protected/time-pages",
        "protected/device-identifiers/devices/a",
        "protected/device-identifiers/devices/b",
        "flmsl/r1/req",
        "dn-a/msl-req",
        "protected/views/.ns-a",
        "secrets/sa",
    ):
        os.makedirs(os.path.join(state, d))
    Path(state, "dn-b/p/secret").write_text("b")
    Path(state, "secrets/sa/launch.json").write_text("{}")
    Path(state, "machine.json").write_text("m1")
    for name in ("in_bound", "cover_ours", "planted_link"):
        for d in ("protected", "dn-a"):
            os.makedirs(os.path.join(tmp, "other-" + name, d))
    os.makedirs(os.path.join(tmp, "other-planted_link", "dn-a", "msl-req"))
    os.makedirs(os.path.join(tmp, "other-planted_link", "flmsl"))
    os.makedirs(os.path.join(tmp, "outside", "req"))
    os.symlink(
        os.path.join(tmp, "outside"),
        os.path.join(tmp, "other-planted_link", "flmsl", "r2"),
    )
    for page in ("ra.page", "rb.page"):
        Path(state, "protected/time-pages", page).write_text(page)
    Path(state, "flmsl/r1/req/b-shader").write_text("b")
    ng.check_errno(
        lc.mount(b"prefix", os.path.join(state, "dn-a/p").encode(), b"tmpfs", 0, None),
        "prefix",
    )
    go_r, go_w = os.pipe()
    done_r, done_w = os.pipe()
    out_r, out_w = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            ng.check_errno(lc.unshare(ng.CLONE_NEWNS), "unshare")
            ng.check_errno(
                lc.mount(b"none", b"/", None, ng.MS_REC | ng.MS_SLAVE, None), "rslave"
            )
            ng.confine_state(
                lc,
                state,
                os.getuid(),
                [
                    ("dir", ("dn-a",), True),
                    ("dir", ("appdata", "a"), True),
                    ("dir", ("secrets", "sa"), True),
                    ("dir", ("cache", "runtimes"), True),
                    ("file", ("machine.json",), True),
                    ("dir", ("protected", "absent"), False),
                    ("dir", ("frostline-apps",), True, ("dn-a", "v", "apps")),
                    ("dir", ("protected",), True),
                    ("cover", ("protected", "time-pages")),
                    ("file", ("protected", "time-pages", "ra.page"), True),
                    ("cover", ("protected", "device-identifiers", "devices")),
                    ("dir", ("protected", "device-identifiers", "devices", "a"), True),
                    ("dir", ("flmsl",), True),
                    ("dir", ("flmsl", "r1", "req"), True, ("dn-a", "msl-req")),
                    ("dir", ("dn-spare",), True, ("protected", "views", ".ns-a")),
                ],
                masks=("core-io",),
            )
            refusals = {}
            for name, bad in (
                (
                    "in_bound",
                    [
                        ("dir", ("protected",), True),
                        ("dir", ("protected", "new"), True, ("dn-a",)),
                    ],
                ),
                ("cover_ours", [("dir", ("dn-a",), True), ("cover", ("x",))]),
                (
                    "planted_link",
                    [
                        ("dir", ("dn-a",), True),
                        ("dir", ("flmsl",), True),
                        ("dir", ("flmsl", "r2", "req"), True, ("dn-a", "msl-req")),
                    ],
                ),
            ):
                try:
                    ng.confine_state(
                        lc, os.path.join(tmp, "other-" + name), os.getuid(), bad
                    )
                    refusals[name] = "made"
                except ng.Refused as error:
                    refusals[name] = (
                        "refused"
                        if "bound" in str(error)
                        or "not a folder" in str(error)
                        or "not a plain folder" in str(error)
                        else str(error)
                    )
            os.write(go_w, b"1")
            os.read(done_r, 1)  # the outer namespace made dn-c and a mount under dn-a/p
            got: dict = {
                "root": sorted(os.listdir(state)),
                "appdata": sorted(os.listdir(os.path.join(state, "appdata"))),
            }
            got["absent"] = {
                n: not os.path.exists(os.path.join(state, n))
                for n in ("dn-b", "dn-c", "appdata/b", "cache/other")
            }
            got["machine"] = Path(state, "machine.json").read_text()
            got["late_mount"] = os.path.ismount(os.path.join(state, "dn-a/p/late"))
            got["apps"] = sorted(os.listdir(os.path.join(state, "frostline-apps")))
            got["refusals"] = refusals
            got[
                "owned"
            ] = {  # the state root and the folders made for entries are the account's own, 0700, as the state is
                n: [
                    os.stat(os.path.join(state, n)).st_uid == os.getuid(),
                    oct(os.stat(os.path.join(state, n)).st_mode & 0o777),
                ]
                for n in ("", "appdata", "protected/time-pages")
            }
            os.unlink(
                os.path.join(state, "secrets/sa/launch.json")
            )  # the runner, once it read its payload
            got["outside_mounted"] = os.path.ismount(
                os.path.join(tmp, "outside", "req")
            )
            got["pages"] = sorted(
                os.listdir(os.path.join(state, "protected/time-pages"))
            )
            Path(state, "protected/time-pages/ra.page").write_text("ra2")
            got["page_shared"] = Path(state, "protected/time-pages/ra.page").read_text()
            got["ids"] = sorted(
                os.listdir(os.path.join(state, "protected/device-identifiers/devices"))
            )
            got["req"] = sorted(os.listdir(os.path.join(state, "flmsl/r1/req")))
            # a view build in the spare, at a path with no link in it (the view builder refuses one), moved into views through
            # the protected path: one mount with them
            os.makedirs(os.path.join(state, "dn-spare/p/runtime-resources"))
            got["spare_plain"] = os.path.realpath(
                os.path.join(state, "dn-spare/p")
            ) == os.path.join(state, "dn-spare/p")
            os.rename(
                os.path.join(state, "protected/views/.ns-a/p/runtime-resources"),
                os.path.join(state, "protected/views/.build-x"),
            )
            got["build_moved"] = os.path.isdir(
                os.path.join(state, "protected/views/.build-x")
            )
            got["app_bytes"] = Path(state, "frostline-apps/app-a/bin").read_text()
            for key, path in (
                ("own_write", "dn-a/p/x"),
                ("root_write", "new"),
                ("nested_write", "appdata/c"),
            ):
                try:
                    Path(state, path).write_text("x")
                    got[key] = "ok"
                except OSError as error:
                    got[key] = __import__("errno").errorcode[error.errno or 0]
            target = os.path.join(state, "core-io")
            with open("/proc/self/mountinfo") as f:
                got["core_io_masks"] = sum(
                    1
                    for line in f
                    if line.split()[4] == target and "frostline-nsguard" in line
                )
            os.write(out_w, json.dumps(got).encode())
            os._exit(0)
        except BaseException as error:  # noqa: BLE001
            os.write(out_w, json.dumps({"error": repr(error)}).encode())
            os._exit(1)
    os.close(go_w)  # a child that died before its signal ends the wait (EOF)
    os.close(out_w)
    os.read(go_r, 1)
    os.makedirs(os.path.join(state, "dn-c"))
    os.makedirs(os.path.join(state, "dn-a/p/late"))
    ng.check_errno(
        lc.mount(
            b"late", os.path.join(state, "dn-a/p/late").encode(), b"tmpfs", 0, None
        ),
        "late",
    )
    Path(state, "frostline-apps/app-a/bin").write_text("A")
    os.mkdir(
        os.path.join(state, "dn-a/v/apps/app-a")
    )  # the host shows a staged app to the device after its tree started
    ng.check_errno(
        lc.mount(
            os.path.join(state, "frostline-apps/app-a").encode(),
            os.path.join(state, "dn-a/v/apps/app-a").encode(),
            None,
            ng.MS_BIND,
            None,
        ),
        "show app",
    )
    os.write(done_w, b"1")
    _, status = os.waitpid(pid, 0)
    got = json.loads(os.read(out_r, 1 << 16))
    got["outer_root"] = sorted(os.listdir(state))
    got["outer_page"] = Path(state, "protected/time-pages/ra.page").read_text()
    got["outer_secrets"] = os.listdir(os.path.join(state, "secrets/sa"))
    print(json.dumps(got))
    sys.exit(0 if status == 0 else 1)


def probe_store(tmp: str) -> None:
    import errno

    sys.path.insert(0, str(HELPER.parent))
    import fcntl

    import frostline_mount as fm

    lc = ng.libc()
    state = os.path.join(tmp, "state")
    os.mkdir(state)
    ng.check_errno(
        lc.mount(b"outer", state.encode(), b"tmpfs", 0, b"mode=0755"), "outer state"
    )
    ng.check_errno(
        lc.mount(b"none", state.encode(), None, ng.MS_REC | (1 << 20), None),
        "make shared",
    )  # MS_SHARED
    for d in (
        "dn-0000000a/p",
        "appdata/d1/com.a",
        "appdata/d1/com.b",
        "appdata/d1/com.late",
        "appdata/d1/com.a/geo-cache",
        "appdata/d1/com.b/geo-cache",
        "appdata/d1/.frostline-geo",
        "appdata/d1/.frostline-indium",
    ):
        os.makedirs(os.path.join(state, d))
    for name, text in (
        ("com.a/home", "A"),
        ("com.b/secret", "B"),
        ("com.a/geo-cache/marker", "a"),
        ("com.b/geo-cache/marker", "b"),
        (".frostline-geo/marker", "old"),
        ("com.late/home", "L"),
        (".com.a.lock", ""),
        (".com.b.lock", ""),
        (".com.late.lock", ""),
    ):
        Path(state, "appdata/d1", name).write_text(text)

    def verb(*argv: str) -> int:
        try:
            return int(
                fm.mount_verb(list(argv), Path(state), os.getuid(), os.getgid()) or 0
            )
        except SystemExit as stop:
            return int(stop.code or 0)

    shown = [
        verb("show", "appdata", "d1/" + name, "dn-0000000a")
        for name in ("com.a", ".com.a.lock", ".frostline-indium", ".frostline-geo")
    ]

    def err(fn: Callable[[], object]) -> str:
        try:
            fn()
            return "ok"
        except OSError as error:
            return errno.errorcode[error.errno or 0]

    go_r, go_w = os.pipe()
    done_r, done_w = os.pipe()
    out_r, out_w = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            ng.check_errno(lc.unshare(ng.CLONE_NEWNS), "unshare")
            ng.check_errno(
                lc.mount(b"none", b"/", None, ng.MS_REC | ng.MS_SLAVE, None), "rslave"
            )
            ng.confine_state(
                lc,
                state,
                os.getuid(),
                [
                    ("dir", ("dn-0000000a",), True),
                    ("dir", ("appdata",), True, ("dn-0000000a", "v", "appdata")),
                ],
            )
            d1 = os.path.join(state, "appdata", "d1")
            got: dict = {
                "shown": shown,
                "appdata": sorted(os.listdir(os.path.join(state, "appdata"))),
                "device": sorted(os.listdir(d1)),
            }
            got["other"] = {
                "stat": err(lambda: os.stat(os.path.join(d1, "com.b"))),
                "open": err(lambda: open(os.path.join(d1, "com.b/secret")).close()),
                "list": err(lambda: os.listdir(os.path.join(d1, "com.b"))),
                "lock": err(
                    lambda: os.open(os.path.join(d1, ".com.b.lock"), os.O_RDWR)
                ),
                "caches": err(
                    lambda: open(os.path.join(d1, "com.b/geo-cache/marker")).close()
                ),
            }

            def lock() -> None:
                fd = os.open(os.path.join(d1, ".com.a.lock"), os.O_RDWR)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                finally:
                    os.close(fd)

            got["own"] = {
                "read": Path(d1, "com.a/home").read_text(),
                "write": err(lambda: Path(d1, "com.a/new").write_text("x")),
                "lock": err(lock),
            }
            got["caches"] = [
                Path(d1, "com.a/geo-cache/marker").read_text(),
                err(lambda: Path(d1, "com.a/geo-cache/t").write_text("g")),
                err(lambda: Path(d1, ".frostline-indium/t").write_text("i")),
            ]
            os.write(go_w, b"1")
            os.read(done_r, 1)  # the outer namespace showed com.late
            got["late"] = Path(d1, "com.late/home").read_text()
            os.write(out_w, json.dumps(got).encode())
            os._exit(0)
        except BaseException as error:  # noqa: BLE001
            os.write(out_w, json.dumps({"error": repr(error)}).encode())
            os._exit(1)
    os.close(go_w)
    os.close(out_w)
    os.read(go_r, 1)
    verb("show", "appdata", "d1/com.late", "dn-0000000a")
    os.write(done_w, b"1")
    _, status = os.waitpid(pid, 0)
    got = json.loads(os.read(out_r, 1 << 16))
    data = os.path.join(state, "appdata/d1")
    got["outer"] = [
        Path(data, rel).read_text()
        for rel in ("com.a/new", "com.a/geo-cache/t", ".frostline-indium/t")
    ]
    old = sorted(os.listdir(os.path.join(data, ".frostline-geo")))
    got["old_geo"] = "kept as it was" if old == ["marker"] else old
    print(json.dumps(got))
    sys.exit(0 if status == 0 else 1)


if __name__ == "__main__":
    if sys.argv[2:] == ["store"]:
        probe_store(sys.argv[1])
    else:
        probe(sys.argv[1])
