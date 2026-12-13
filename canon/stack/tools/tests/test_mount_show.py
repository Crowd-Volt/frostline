"""`frostline_mount.py show`: the host shows one staged app (read-only) or one device's saved data to one device, under its own
dn-*/v, on the real kernel in a user and mount namespace the test makes."""

import json
import subprocess
import sys
import tempfile
import unittest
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
        self.assertEqual(got["appdata"], [0, "D", "ok"])
        self.assertEqual(
            got["swapped"], [0, "B"]
        )  # a show after the folder was replaced shows the new one
        self.assertEqual(got["umount"], [0, False])
        self.assertEqual(got["refused"], {k: 2 for k in got["refused"]})
        self.assertEqual(len(got["refused"]), 8)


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
        "dn-abcdef01",
        "dn-0000000a/v/apps/app2",
    ):
        (state / d).mkdir(parents=True)
    (state / "frostline-apps/app1/bin").write_text("A")
    (state / "appdata/dev1/home").write_text("D")
    (state / "dn-0000000a/v/apps/app2/x").write_text("not empty")
    (state / "frostline-apps/linked").symlink_to("app1")
    uid = os.getuid()

    def verb(*argv: str) -> int:
        try:
            return int(fm.mount_verb(list(argv), state, uid, uid) or 0)
        except SystemExit as stop:
            return int(stop.code or 0)

    got: dict = {}
    shown = state / "dn-abcdef01/v/apps/app1"
    rc = verb("show", "apps", "app1", "dn-abcdef01")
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
    data = state / "dn-abcdef01/v/appdata/dev1"
    rc = verb("show", "appdata", "dev1", "dn-abcdef01")
    (data / "geo").write_text("g")
    got["appdata"] = [
        rc,
        (data / "home").read_text(),
        "ok" if (state / "appdata/dev1/geo").exists() else "lost",
    ]
    # relaunch --app swaps a live slot by rename: a second show detaches the old folder's bind and shows the new folder
    (state / "frostline-apps/.app1.next").mkdir()
    (state / "frostline-apps/.app1.next/bin").write_text("B")
    os.rename(state / "frostline-apps/app1", state / "frostline-apps/.app1.old")
    os.rename(state / "frostline-apps/.app1.next", state / "frostline-apps/app1")
    got["swapped"] = [
        verb("show", "apps", "app1", "dn-abcdef01"),
        (shown / "bin").read_text(),
    ]
    got["umount"] = [verb("umount", str(shown)), os.path.ismount(shown)]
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
    print(json.dumps(got))


if __name__ == "__main__":
    probe(sys.argv[1])
