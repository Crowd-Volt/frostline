"""publish_group_containers gives each app-group container of the device home its container metadata and a class-folder entry
(Containers/Shared/AppGroup/<uuid>), and keeps the system group's real folder in the class folder. It makes, moves and removes names
by folder fd below the guest write root: a link the app left at Library/Group Containers, Containers, or a system group's entry is
never followed; what it names outside the home is left untouched and the record names the refusal. A home with no such link gets
the same layout as before. Host-only; run.py from source."""

import importlib.util
import os
import plistlib
import stat
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
RUN_PY = ROOT / "runtime/demoapp-launch/run.py"
spec = importlib.util.spec_from_file_location("provider_runner_group_publish", RUN_PY)
assert spec is not None and spec.loader is not None
runner: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

SYSTEM = "group.com.apple.FileProvider.LocalStorage"
APP = "group.org.example.shared"
META = ".com.apple.mobile_container_manager.metadata.plist"


def group_uuid(gid: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "frostline-group:" + gid)).upper()


def meta_bytes(gid: str) -> bytes:
    return plistlib.dumps(
        {
            "MCMMetadataIdentifier": gid,
            "MCMMetadataContentClass": 7,
            "MCMMetadataSchemaVersion": 1,
            "MCMMetadataUUID": group_uuid(gid),
            "MCMMetadataInfo": {},
        },
        fmt=plistlib.FMT_BINARY,
    )


def tree(top: Path) -> dict[str, tuple[str, bytes | str | None]]:
    """every name below TOP: (kind and mode, a file's bytes / a link's target / None for a folder)"""
    out: dict[str, tuple[str, bytes | str | None]] = {}
    for p in sorted(top.rglob("*")):
        st = os.lstat(p)
        kind = "l" if p.is_symlink() else "d" if p.is_dir() else "f"
        mode = f"{kind} {stat.S_IMODE(st.st_mode):o}"
        out[str(p.relative_to(top))] = (
            mode,
            os.readlink(p)
            if p.is_symlink()
            else None
            if p.is_dir()
            else p.read_bytes(),
        )
    return out


class Publish(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.prefix = base / "demoapp-launch/r/20261213T000000Z-abcd/p"
        self.users = self.prefix / "Users/runner"
        (self.users / "Library/Preferences").mkdir(parents=True)
        os.symlink("../../shared-resources/var", self.users / "var")
        self.outside = base / "outside"
        (self.outside / SYSTEM / "File Provider Storage").mkdir(parents=True)
        (self.outside / SYSTEM / "kept.txt").write_bytes(b"outside file")
        (self.outside / APP).mkdir()
        (self.outside / "Shared/AppGroup").mkdir(parents=True)
        self.outside_before = tree(self.outside)

    def publish(self) -> dict[str, Any]:
        """its record; the folder outside the home is checked first, also when the call raised"""
        try:
            return runner.publish_group_containers(self.users)
        finally:
            self.assert_outside_untouched()

    def assert_outside_untouched(self) -> None:
        self.assertEqual(tree(self.outside), self.outside_before)

    def test_a_home_without_links_gets_the_usual_layout(self) -> None:
        groups = self.users / "Library/Group Containers"
        (groups / APP).mkdir(parents=True)
        (groups / APP / "data.bin").write_bytes(b"app group data")
        (groups / SYSTEM).mkdir()  # an older layout: the system group as a folder
        (groups / SYSTEM / "picked.txt").write_bytes(b"picked")
        out = self.publish()
        su, au = group_uuid(SYSTEM), group_uuid(APP)
        self.assertEqual(
            out,
            {
                "published": [
                    {"id": SYSTEM, "uuid": su, "real": "class directory"},
                    {"id": APP, "uuid": au},
                ],
                "created": [SYSTEM],
                "moved": [SYSTEM],
                "refused": [],
            },
        )
        got = {
            k: v
            for k, v in tree(self.users).items()
            if k.startswith(("Containers", "Library/Group"))
        }
        cls, lib = "Containers/Shared/AppGroup", "Library/Group Containers"
        mask = os.umask(0)
        os.umask(mask)
        d, f = f"d {0o777 & ~mask:o}", f"f {0o666 & ~mask:o}"
        self.assertEqual(
            {k: (v[0][0], v[1]) for k, v in got.items()},
            {
                "Containers": ("d", None),
                "Containers/Shared": ("d", None),
                cls: ("d", None),
                cls + "/" + au: ("l", "../../../Library/Group Containers/" + APP),
                cls + "/" + su: ("d", None),
                cls + "/" + su + "/" + META: ("f", meta_bytes(SYSTEM)),
                cls + "/" + su + "/File Provider Storage": ("d", None),
                cls + "/" + su + "/picked.txt": ("f", b"picked"),
                lib: ("d", None),
                lib + "/" + APP: ("d", None),
                lib + "/" + APP + "/" + META: ("f", meta_bytes(APP)),
                lib + "/" + APP + "/data.bin": ("f", b"app group data"),
                lib + "/" + SYSTEM: ("l", "../../" + cls + "/" + su),
            },
        )
        for k in (cls, cls + "/" + su + "/File Provider Storage"):
            self.assertEqual(got[k][0], d, k)
        self.assertEqual(got[cls + "/" + su + "/" + META][0], f)
        again = self.publish()  # a second launch on the same home changes nothing
        self.assertEqual(
            (again["created"], again["moved"], again["refused"]), ([], [], [])
        )
        self.assertEqual(
            {
                k: v
                for k, v in tree(self.users).items()
                if k.startswith(("Containers", "Library/Group"))
            },
            got,
        )

    def test_a_link_at_a_parent_folder_is_not_followed(self) -> None:
        cases = {
            "Library/Group Containers, absolute": ("Library/Group Containers", None),
            "Library/Group Containers, up and out": ("Library/Group Containers", ".."),
            "Containers, absolute": ("Containers", None),
            "Containers, up and out": ("Containers", ".."),
        }
        for what, (rel, target) in cases.items():
            with self.subTest(what=what):
                self.setUp()  # each case on a new run
                at = self.users / rel
                at.parent.mkdir(parents=True, exist_ok=True)
                if target is None:
                    target = str(self.outside)
                else:  # a `..` chain from the link's folder
                    target = os.path.relpath(self.outside, at.parent)
                os.symlink(target, at)
                self.assertEqual(at.resolve(), self.outside.resolve())
                out = self.publish()
                self.assertEqual(
                    [r["path"] for r in out["refused"]],
                    ["Containers/Shared/AppGroup" if rel == "Containers" else rel],
                )
                self.assertEqual(out["published"], [])
                self.assertEqual(os.readlink(at), target)

    def test_a_system_group_entry_linked_out_of_the_home_is_refused(self) -> None:
        for target in ("outside, absolute", "up and out"):
            with self.subTest(target=target):
                self.setUp()
                os.rmdir(self.outside / SYSTEM / "File Provider Storage")
                self.outside_before = tree(self.outside)
                groups = self.users / "Library/Group Containers"
                (groups / APP).mkdir(parents=True)
                link = (
                    str(self.outside / SYSTEM)
                    if target == "outside, absolute"
                    else os.path.relpath(self.outside / SYSTEM, groups)
                )
                os.symlink(link, groups / SYSTEM)
                self.assertTrue((groups / SYSTEM / "kept.txt").is_file())
                out = self.publish()
                self.assertEqual(
                    [r["path"] for r in out["refused"]],
                    ["Library/Group Containers/" + SYSTEM],
                )
                self.assertEqual(
                    out["published"], [{"id": APP, "uuid": group_uuid(APP)}]
                )
                self.assertEqual(os.readlink(groups / SYSTEM), link)

    def test_an_app_group_linked_out_of_the_home_is_left_and_named(self) -> None:
        groups = self.users / "Library/Group Containers"
        groups.mkdir(parents=True)
        os.symlink(self.outside / APP, groups / APP)
        out = self.publish()
        self.assertEqual(
            [r["path"] for r in out["refused"]], ["Library/Group Containers/" + APP]
        )
        self.assertFalse(
            os.path.lexists(self.users / "Containers/Shared/AppGroup" / group_uuid(APP))
        )

    def test_a_link_or_fifo_at_a_metadata_name_is_refused_without_blocking(
        self,
    ) -> None:
        for what in ("link out", "dangling link out", "fifo"):
            with self.subTest(what=what):
                self.setUp()
                group = self.users / "Library/Group Containers" / APP
                group.mkdir(parents=True)
                if what == "fifo":
                    os.mkfifo(group / META)
                else:
                    target = self.outside / APP / ("meta" if "dangling" in what else "")
                    os.symlink(target, group / META)
                box: list[dict[str, Any]] = []
                t = threading.Thread(
                    target=lambda box=box: box.append(self.publish()), daemon=True
                )
                t.start()
                t.join(10)
                self.assertTrue(box, "publishing blocked")
                self.assertEqual(
                    [r["path"] for r in box[0]["refused"]],
                    ["Library/Group Containers/" + APP],
                )
                self.assertFalse(
                    os.path.lexists(
                        self.users / "Containers/Shared/AppGroup" / group_uuid(APP)
                    )
                )

    def test_at_most_the_cap_of_app_groups_is_published(self) -> None:
        groups = self.users / "Library/Group Containers"
        names = [
            f"group.org.example.g{i:04d}"
            for i in range(runner.GROUP_CONTAINERS_MAX + 40)
        ]
        for n in names:
            (groups / n).mkdir(parents=True)
        out = self.publish()
        apps = [p["id"] for p in out["published"] if "real" not in p]
        self.assertEqual(apps, names[: runner.GROUP_CONTAINERS_MAX])
        self.assertEqual(len(out["refused"]), 1)
        self.assertEqual(out["refused"][0]["count"], 40)
        self.assertEqual(
            out["refused"][0]["names"], names[runner.GROUP_CONTAINERS_MAX :][:64]
        )
        self.assertFalse((groups / names[-1] / META).exists())


if __name__ == "__main__":
    unittest.main()
