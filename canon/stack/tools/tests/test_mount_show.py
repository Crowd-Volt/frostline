"""`frostline_mount.py show`: the host shows one staged app (read-only) or one device's saved data to one device, under its own
dn-*/v, on the real kernel in a user and mount namespace the test makes."""

import json
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

SCRIPT = Path(__file__).resolve()
TOOLS = SCRIPT.parents[1]
UNSHARE = [
    "unshare",
    "--user",
    "--map-root-user",
    "--mount",
    "--propagation",
    "private",
]


class Show(unittest.TestCase):
    def test_show_binds_one_entry_under_the_device_and_refuses_the_rest(self) -> None:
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
            got["apps"], [0, "A", "EROFS", 0]
        )  # shown, readable, read-only, a second show is a no-op
        # a device's saved data: only the one store (the app's own caches in it), the device's Indium cache and that store's
        # lock, never the device folder or another app's caches
        self.assertEqual(
            got["store_view"],
            {
                "entries": [
                    ".com.a.lock",
                    ".frostline-indium",
                    "com.a",
                ],
                "folder": [False, "0o700"],
                "lock": [0, "ok", 0],
                "own_cache": ["a", "ok", False],
                "caches": [0, "ok"],
                "replaced": [0, "new"],
                "lock_umount": [0, False],
            },
        )
        self.assertEqual(got["store_refused"], {k: 2 for k in got["store_refused"]})
        self.assertEqual(len(got["store_refused"]), 12)
        self.assertEqual(
            got["swapped"], [0, "B"]
        )  # a show after the folder was replaced shows the new one
        self.assertEqual(got["umount"], [0, False])
        # what is there already, asked without the service: never of a folder that was replaced, taken off or is another's
        self.assertEqual(
            got["already"],
            {
                "nothing": False,
                "shown": True,
                "swapped": False,
                "shown again": True,
                "taken off": False,
                "store": True,
                "lock": True,
                "replaced store": False,
                "its lock": True,
                "never shown": False,
                "missing": False,
                "another store there": False,
                "whole root bound": False,
            },
        )
        self.assertEqual(got["refused"], {k: 2 for k in got["refused"]})
        self.assertEqual(len(got["refused"]), 8)
        # what a runner can put in its own tree (a plain or foreign folder at a store's name, a link or FIFO at a lock's name, an
        # old whole-device bind) and a lock source that is not a file: each refused by its own check
        self.assertEqual(got["guards"], {k: 2 for k in got["guards"]}, got["guards"])
        self.assertEqual(len(got["guards"]), 10)
        self.assertTrue(
            got["guard_lock_kept"]
        )  # the refused umount left the lock file shown


class ShownPlaces(unittest.TestCase):
    def test_umount_takes_one_shown_entry_and_nothing_around_it(self) -> None:
        sys.path.insert(0, str(TOOLS))
        import frostline_mount as fm

        state = Path("/st")
        view = state / "dn-0123abcd/v"
        for path, want in (
            ("apps/app1", True),
            ("appdata/d1/com.a", True),
            ("appdata/d1/.com.a.lock", True),
            ("appdata/d1/.frostline-indium", True),
            (
                "appdata/d1/.frostline-geo",
                False,
            ),  # the old device-wide map cache: an app's caches are in its store
            ("appdata/d1", False),  # the device folder is never shown whole
            ("appdata/d1/.other", False),
            ("appdata/d1/com.a/x", False),
            ("apps/app1/x", False),
            ("apps", False),
        ):
            with self.subTest(path=path):
                self.assertEqual(fm.is_shown(view / path, state), want)


def probe(tmp: str) -> None:
    import errno
    import os

    sys.path.insert(0, str(TOOLS))
    import frostline_mount as fm

    state = Path(tmp, "state")
    for d in (
        "frostline-apps/app1",
        "frostline-apps/app2",
        "appdata/dev1",
        "appdata/dev2/com.a/deeper",
        "appdata/dev2/com.b",
        "appdata/dev2/com.a/geo-cache",
        "appdata/dev2/com.b/geo-cache",
        "appdata/dev2/.frostline-geo",
        "appdata/dev2/.frostline-indium",
        "appdata/dev2/.other",
        "appdata/dev2/.com.d.lock",
        "appdata/dev2/com.d",
        "appdata/dev2/com.e",
        "appdata/dev3/com.a",
        "dn-abcdef01",
        "dn-0000000b",
        "dn-0000000a/v/apps/app2",
    ):
        (state / d).mkdir(parents=True)
    (state / "frostline-apps/app1/bin").write_text("A")
    (state / "dn-0000000a/v/apps/app2/x").write_text("not empty")
    (state / "frostline-apps/linked").symlink_to("app1")
    for lock in (".com.a.lock", ".com.b.lock"):
        (state / "appdata/dev2" / lock).write_text("")
    (state / "appdata/dev2/com.b/secret").write_text("b")
    (state / "appdata/dev2/com.a/geo-cache/marker").write_text("a")
    (state / "appdata/dev2/com.b/geo-cache/marker").write_text("b")
    (state / "appdata/dev2/linked").symlink_to("com.a")
    (state / "appdata/dev2/.com.e.lock").symlink_to(".com.a.lock")
    (state / "appdata/dev3/.com.a.lock").write_text("")
    uid = os.getuid()

    def verb(*argv: str) -> int:
        try:
            return int(fm.mount_verb(list(argv), state, uid, uid) or 0)
        except SystemExit as stop:
            return int(stop.code or 0)

    def there(kind: str, name: str, device: str = "dn-abcdef01") -> bool:
        return fm.already_shown(kind, name, device, state)

    got: dict = {}
    already = got["already"] = {"nothing": there("apps", "app1")}
    shown = state / "dn-abcdef01/v/apps/app1"
    rc = verb("show", "apps", "app1", "dn-abcdef01")
    already["shown"] = there("apps", "app1")
    try:
        (shown / "new").write_text("x")
        w = "ok"
    except OSError as error:
        w = errno.errorcode[error.errno or 0]
    got["apps"] = [
        rc,
        (shown / "bin").read_text(),
        w,
        verb("show", "apps", "app1", "dn-abcdef01"),
    ]
    # relaunch --app swaps a live slot by rename: a second show detaches the old folder's bind and shows the new folder
    (state / "frostline-apps/.app1.next").mkdir()
    (state / "frostline-apps/.app1.next/bin").write_text("B")
    os.rename(state / "frostline-apps/app1", state / "frostline-apps/.app1.old")
    os.rename(state / "frostline-apps/.app1.next", state / "frostline-apps/app1")
    already["swapped"] = there("apps", "app1")
    got["swapped"] = [
        verb("show", "apps", "app1", "dn-abcdef01"),
        (shown / "bin").read_text(),
    ]
    already["shown again"] = there("apps", "app1")
    got["umount"] = [verb("umount", str(shown)), os.path.ismount(shown)]
    already["taken off"] = there("apps", "app1")
    view = state / "dn-abcdef01/v/appdata/dev2"
    shown = [
        verb("show", "appdata", "dev2/com.a", "dn-abcdef01"),
        verb("show", "appdata", "dev2/.com.a.lock", "dn-abcdef01"),
    ]
    already["store"] = there("appdata", "dev2/com.a")
    already["lock"] = there("appdata", "dev2/.com.a.lock")
    fd = os.open(view / ".com.a.lock", os.O_RDWR)
    os.close(fd)
    (view / "com.a/geo-cache/tile").write_text("t")
    own_cache = [
        (view / "com.a/geo-cache/marker").read_text(),
        "ok" if (state / "appdata/dev2/com.a/geo-cache/tile").exists() else "lost",
        (view / "com.b").exists(),
    ]
    caches = [verb("show", "appdata", "dev2/.frostline-indium", "dn-abcdef01")]
    (view / ".frostline-indium/shader").write_text("s")
    caches.append(
        "ok" if (state / "appdata/dev2/.frostline-indium/shader").exists() else "lost"
    )
    # a clear renames the store aside and makes a new one: a second show shows the new one, the lock stays as it was
    os.rename(state / "appdata/dev2/com.a", state / "appdata/dev2/.com.a.clear")
    (state / "appdata/dev2/com.a").mkdir()
    (state / "appdata/dev2/com.a/meta").write_text("new")
    already["replaced store"] = there("appdata", "dev2/com.a")
    already["its lock"] = there("appdata", "dev2/.com.a.lock")
    already["never shown"] = there("appdata", "dev2/com.b")
    already["missing"] = there("appdata", "dev2/com.none")
    replaced = [
        verb("show", "appdata", "dev2/com.a", "dn-abcdef01"),
        (view / "com.a/meta").read_text(),
    ]
    st = os.stat(view)
    got["store_view"] = {
        "entries": sorted(os.listdir(view)),
        "folder": [os.path.ismount(view), oct(st.st_mode & 0o777)],
        "lock": [
            shown[1],
            "ok",
            verb("show", "appdata", "dev2/.com.a.lock", "dn-abcdef01"),
        ],
        "own_cache": own_cache,
        "caches": caches,
        "replaced": replaced,
    }
    verb("show", "appdata", "dev3/com.a", "dn-0000000b")
    got["store_refused"] = {
        "whole_device": verb("show", "appdata", "dev2", "dn-abcdef01"),
        "link": verb("show", "appdata", "dev2/linked", "dn-abcdef01"),
        "dotdot": verb("show", "appdata", "dev2/..", "dn-abcdef01"),
        "dotdot_device": verb("show", "appdata", "../dev2", "dn-abcdef01"),
        "other_dot": verb("show", "appdata", "dev2/.other", "dn-abcdef01"),
        "old_geo": verb("show", "appdata", "dev2/.frostline-geo", "dn-abcdef01"),
        "nested": verb("show", "appdata", "dev2/com.a/deeper", "dn-abcdef01"),
        "lock_not_shown": verb("show", "appdata", "dev2/.com.b.lock", "dn-abcdef01"),
        "lock_dir": verb("show", "appdata", "dev2/.com.d.lock", "dn-abcdef01"),
        "lock_link": verb("show", "appdata", "dev2/.com.e.lock", "dn-abcdef01"),
        # the lock of a store shown to another device
        "lock_other_tree": verb("show", "appdata", "dev3/.com.a.lock", "dn-abcdef01"),
        "missing": verb("show", "appdata", "dev2/com.none", "dn-abcdef01"),
    }
    got["store_view"]["lock_umount"] = [
        verb("umount", str(view / ".com.a.lock")),
        Path("/proc/self/mountinfo").read_text().count(str(view / ".com.a.lock")) > 0,
    ]
    got["refused"] = {
        "kind": verb("show", "secrets", "app1", "dn-abcdef01"),
        "dotdot": verb("show", "apps", "..", "dn-abcdef01"),
        "device": verb("show", "apps", "app1", "dn-xyz"),
        "missing": verb("show", "apps", "nope", "dn-abcdef01"),
        "link": verb("show", "apps", "linked", "dn-abcdef01"),
        "busy": verb("show", "apps", "app2", "dn-0000000a"),
        "other_umount": verb("umount", str(state / "appdata/dev1")),
        "dot": verb("show", "apps", ".hidden", "dn-abcdef01"),
    }
    got["guards"], got["guard_lock_kept"] = guards(state, verb)
    already["another store there"] = there("appdata", "dev2/com.a", "dn-0000000d")
    already["whole root bound"] = there("appdata", "dev2/com.a", "dn-00000014")
    print(json.dumps(got))


def guards(state: Path, verb: Callable[..., int]) -> tuple[dict[str, int], bool]:
    """each case passes every check but one; the expected answer is that check's refusal (2)"""
    import os
    import subprocess

    import frostline_mount as fm

    def tree(dn: str, device: str) -> Path:
        view = state / dn / "v/appdata" / device
        view.mkdir(parents=True)
        return view

    def bind(src: Path, dst: Path) -> None:
        subprocess.run(["mount", "--bind", str(src), str(dst)], check=True)

    for d in (
        "appdata/dev4/com.f",
        "appdata/dev4/.com.f.lock",
        "appdata/dev5/com.g",
        "appdata/dev6/com.h",
    ):
        (state / d).mkdir(parents=True)
    (state / "appdata/dev5/.com.g.lock").symlink_to("../dev2/.com.a.lock")
    out = {}
    # the lock of a store whose name in the tree is a plain folder the runner made, or a mount of another store
    (tree("dn-0000000c", "dev2") / "com.a").mkdir()
    out["lock_beside_a_plain_folder"] = verb(
        "show", "appdata", "dev2/.com.a.lock", "dn-0000000c"
    )
    (tree("dn-0000000d", "dev2") / "com.a").mkdir()
    bind(state / "appdata/dev2/com.b", state / "dn-0000000d/v/appdata/dev2/com.a")
    out["lock_beside_another_store"] = verb(
        "show", "appdata", "dev2/.com.a.lock", "dn-0000000d"
    )
    # a lock source that is a directory or a link, beside its shown store
    tree("dn-0000000e", "dev4")
    verb("show", "appdata", "dev4/com.f", "dn-0000000e")
    out["lock_source_dir"] = verb("show", "appdata", "dev4/.com.f.lock", "dn-0000000e")
    tree("dn-0000000f", "dev5")
    verb("show", "appdata", "dev5/com.g", "dn-0000000f")
    out["lock_source_link"] = verb("show", "appdata", "dev5/.com.g.lock", "dn-0000000f")
    # the tree's appdata folder is a bind of the whole saved-data root: its store folder is the real store, not a mount of it
    (state / "dn-00000014/v/appdata").mkdir(parents=True)
    bind(state / "appdata", state / "dn-00000014/v/appdata")
    out["lock_under_a_bound_appdata_root"] = verb(
        "show", "appdata", "dev2/.com.a.lock", "dn-00000014"
    )
    # the device folder in the tree is an old bind of the whole device folder
    bind(state / "appdata/dev6", tree("dn-00000010", "dev6"))
    out["old_whole_device_bind"] = verb("show", "appdata", "dev6/com.h", "dn-00000010")
    # a FIFO or a link the runner put at the lock's name in its tree
    view = tree("dn-00000011", "dev2")
    verb("show", "appdata", "dev2/com.a", "dn-00000011")
    os.mkfifo(view / ".com.a.lock")
    out["lock_target_fifo"] = verb("show", "appdata", "dev2/.com.a.lock", "dn-00000011")
    view = tree("dn-00000012", "dev2")
    verb("show", "appdata", "dev2/com.a", "dn-00000012")
    (view / ".com.a.lock").symlink_to("com.a/meta")
    out["lock_target_link"] = verb("show", "appdata", "dev2/.com.a.lock", "dn-00000012")
    # umount of a link at a lock's name (to the tree's shown lock file): never followed to what it names
    view = tree("dn-00000013", "dev2")
    verb("show", "appdata", "dev2/com.a", "dn-00000013")
    verb("show", "appdata", "dev2/.com.a.lock", "dn-00000013")
    (view / ".com.y.lock").symlink_to(".com.a.lock")
    out["umount_link_by_path"] = verb(
        "umount", str(view / ".com.y.lock")
    )  # refused as not canonical
    try:  # a link swapped in after that check: umount_file itself never follows it
        out["umount_link_swapped_in"] = int(
            fm.umount_file(state, view / ".com.y.lock", os.getuid()) or 0
        )
    except SystemExit as stop:
        out["umount_link_swapped_in"] = int(stop.code or 0)
    kept = Path("/proc/self/mountinfo").read_text().count(str(view / ".com.a.lock")) > 0
    return out, kept


if __name__ == "__main__":
    probe(sys.argv[1])
