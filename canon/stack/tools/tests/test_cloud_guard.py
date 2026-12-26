"""No device reaches a cloud's metadata addresses (frostline_forward_lease.CloudGuard, frostline_nsd.refuse_cloud). Kernel runs the real rules in
a private user and net namespace (`unshare -Urn`, cloud_guard_kernel.py) and skips where there is none, or no nft.
Run: python3 -m unittest canon/stack/tools/tests/test_cloud_guard.py"""

import contextlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.dont_write_bytecode = True
sys.path.insert(0, TOOLS)
import frostline_forward_lease as FL  # noqa: E402
import frostline_nsd as N  # noqa: E402

UNIT = "/user.slice/user-1001.slice/user@1001.service/app.slice/app-frostline.slice/ios-linux-app-x.service"


def can_run() -> bool:
    """a private namespace with nft, in a cgroup below the root (the rules name a cgroup by its level)"""
    if not shutil.which("unshare") or not os.access(FL.NFT, os.X_OK):
        return False
    if Path("/proc/self/cgroup").read_text().strip() in ("", "0::/"):
        return False
    try:
        p = subprocess.run(
            ["unshare", "-Urn", FL.NFT, "list", "ruleset"],
            capture_output=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return p.returncode == 0


class Kernel(unittest.TestCase):
    @unittest.skipUnless(
        can_run(), "needs unprivileged user and net namespaces and nft"
    )
    def test_a_device_is_refused_at_once_and_nobody_else_is(self) -> None:
        scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, scratch, True)
        p = subprocess.run(
            [
                "unshare",
                "-Urn",
                sys.executable,
                "-I",
                HERE + "/cloud_guard_kernel.py",
                TOOLS,
                scratch,
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        reached = {"cloud": "connected", "others": "connected/connected"}
        refused = {"cloud": "refused", "others": "connected/connected"}
        self.assertEqual(
            json.loads(p.stdout),
            {
                "before": reached,
                "no_device_no_table": False,
                "made": True,
                "a_device": refused,  # every address of the list, IPv4 and IPv6, and no other
                "a_device_names": reached,  # port 53: on some clouds the DNS server has the same address
                "a_device_udp": "PermissionError",  # the kernel drops it in the sender's own call
                "a_device_v4_in_v6": "refused",
                "again": False,  # whole: nothing is written
                "a_tick": [
                    False,
                    refused,
                ],  # outside the slice: the table remembers the group
                "flushed": reached,
                "a_tick_after_flush": False,
                "a_tick_finds_a_slice": [True, "refused"],
                "after_flush": True,  # the next start
                "repaired": refused,
                "emptied": "connected",
                "after_emptied": True,
                "repaired_again": "refused",
                "a_foreign_rule": [True, "refused", False],
                "redirected": "refused",
                "redirected_without": "connected",
                "other_list": "connected",
                "this_list": [True, "refused"],
                "not_a_device_made": True,
                "not_a_device": reached,
                "gone": [True, None, True, None],  # no device, no table
                "empty_goes": [True, None],
                "a_name_is_no_rule": ["no rule can name this cgroup", False],
                "at_once": True,
            },
        )


class Groups(unittest.TestCase):
    def test_a_devices_group_is_its_accounts_device_slice(self) -> None:
        self.assertEqual(FL.device_group(UNIT), UNIT.rpartition("/")[0])
        legacy = UNIT.replace("app-frostline.slice/", "")
        self.assertEqual(FL.device_group(legacy), legacy)
        launch = Path(TOOLS).parent / "runner/launch.py"
        self.assertIn(f"\nDEVICE_SLICE = '{FL.DEVICE_SLICE}'\n", launch.read_text())

    def test_every_accounts_slice_is_held_and_one_that_is_gone_is_not(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            slices = [
                root + UNIT.rpartition("/")[0].replace("1001", uid)
                for uid in ("1001", "1002")
            ]
            for s in slices:
                os.makedirs(s)
            os.makedirs(slices[0].replace(FL.DEVICE_SLICE, "app-other.slice"))
            pattern = FL.DEVICE_SLICES.replace(FL.CG_ROOT, root)
            with (
                mock.patch.object(FL, "CG_ROOT", root),
                mock.patch.object(FL, "DEVICE_SLICES", pattern),
            ):
                want = {os.stat(s).st_ino: os.path.relpath(s, root) for s in slices}
                self.assertEqual(FL.CloudGuard.groups(), want)
                self.assertEqual(FL.CloudGuard.groups(UNIT), want)
                os.rmdir(slices[1])
                self.assertEqual(
                    list(FL.CloudGuard.groups().values()),
                    [os.path.relpath(slices[0], root)],
                )
                self.assertEqual(
                    len(FL.CloudGuard.groups("/system.slice/none.service")), 1
                )

    def test_a_slice_counts_while_a_process_lives_in_it(self) -> None:
        """systemd keeps a slice, and its cgroup, after its last unit has ended"""
        with tempfile.TemporaryDirectory() as root:
            path = root + UNIT.rpartition("/")[0]
            os.makedirs(path)
            events, held = Path(path, "cgroup.events"), {}
            with (
                mock.patch.object(FL, "CG_ROOT", root),
                mock.patch.object(FL, "DEVICE_SLICES", path),
            ):
                for text, there in (
                    ("populated 1\nfrozen 0\n", 1),
                    ("populated 0\nfrozen 0\n", 0),
                    ("", 1),  # nobody can say
                ):
                    with self.subTest(text):
                        events.write_text(text)
                        self.assertEqual(len(FL.CloudGuard.groups(None, held)), there)
                        held = held or FL.CloudGuard.groups()
                events.write_text("populated 0\n")
                self.assertEqual(FL.CloudGuard.groups(UNIT), held, "one starts in it")

    def test_the_rule_names_the_group_by_its_level(self) -> None:
        text = FL.CloudGuard.table({7: UNIT.rpartition("/")[0][1:]})
        self.assertEqual(
            text.count(f'socket cgroupv2 level 5 "{UNIT.rpartition("/")[0][1:]}"'), 2
        )

    def test_a_slice_that_ends_meanwhile_is_looked_at_again(self) -> None:
        class Racing(FL.CloudGuard):
            tries = 0

            def there(self) -> tuple[bool, dict[str, str]] | None:
                return None

            def run(self, args: list[str], script: str | None = None) -> str:
                self.tries += 1
                if self.tries < need:
                    raise FL.Refused("forward-firewall", "nft: cgroupv2 path fails")
                return ""

        with (
            tempfile.TemporaryDirectory() as d,
            mock.patch.object(FL.CloudGuard, "groups", return_value={7: "a"}),
        ):
            need = 3
            self.assertTrue(Racing(lock=d + "/lock").hold())
            need = 9
            with self.assertRaises(FL.Refused):
                Racing(lock=d + "/lock").hold()


class Service(unittest.TestCase):
    def say(
        self, starting: str | None, nft: bool, error: Exception | None = None
    ) -> tuple[str, list[object]]:
        with (
            tempfile.TemporaryDirectory() as d,
            mock.patch.object(N, "CLOUD_WHY", d + "/why"),
            mock.patch.object(N, "forwards_guarded", return_value=nft),
            mock.patch.object(FL.CloudGuard, "hold", side_effect=error) as hold,
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            N.refuse_cloud(starting)
        return err.getvalue(), [c.args for c in hold.call_args_list]

    def test_what_cannot_be_refused_is_said_and_the_device_starts(self) -> None:
        self.assertEqual(self.say(UNIT, True), ("", [(UNIT,)]))
        said, _ = self.say(
            UNIT, True, FL.Refused("forward-firewall", "nft: Operation not permitted")
        )
        self.assertIn(
            "not refused the cloud's metadata addresses: Refused: nft: Operation not permitted",
            said,
        )
        for error in (KeyError("match"), TypeError("x"), RuntimeError("y")):
            self.assertIn(type(error).__name__, self.say(UNIT, True, error)[0])
        said, asked = self.say(UNIT, False)
        self.assertIn("/usr/sbin/nft is missing", said)
        self.assertEqual(asked, [])
        self.assertEqual(
            self.say(None, False), ("", [])
        )  # a tick without nftables says nothing

    def test_a_tick_says_a_reason_once_and_a_start_each_time(self) -> None:
        said = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as d,
            mock.patch.object(N, "CLOUD_WHY", d + "/why"),
            mock.patch.object(N, "forwards_guarded", return_value=True),
            mock.patch.object(FL.CloudGuard, "hold") as hold,
            contextlib.redirect_stderr(said),
        ):
            for error, starting, lines in (
                (OSError("a"), None, 1),
                (OSError("a"), None, 1),
                (OSError("a"), UNIT, 2),
                (OSError("b"), None, 3),
                (None, None, 3),
                (OSError("b"), None, 4),
            ):
                hold.side_effect = error
                N.refuse_cloud(starting)
                self.assertEqual(len(said.getvalue().splitlines()), lines)

    def test_a_tree_is_refused_them_before_it_starts_and_on_every_tick(self) -> None:
        source = Path(N.__file__).read_text()
        spawn = source[source.index("def op_spawn(") :]
        asked = spawn.index("        refuse_cloud(peer.cgroup)\n")
        self.assertLess(asked, spawn.index("pid = fork_apart() if "))
        with (
            mock.patch.object(N, "guard_forwards"),
            mock.patch.object(N, "refuse_cloud") as refuse,
            mock.patch.object(N, "wall_localhost"),
            mock.patch.object(N.ARB, "reconcile"),
            mock.patch.object(N.ARB, "pressure_due", return_value=False),
        ):
            N.tick_work()
        refuse.assert_called_once_with()

    def test_a_service_that_is_stopped_looks_once_more(self) -> None:
        """an older kit, or none, would leave the table where it is"""
        for s in (signal.SIGCHLD, signal.SIGTERM):
            self.addCleanup(signal.signal, s, signal.getsignal(s))
        signal.signal(signal.SIGCHLD, lambda *_: None)

        def look(*args: object) -> None:
            self.assertEqual(args, ())
            self.assertEqual(signal.getsignal(signal.SIGCHLD), signal.SIG_DFL)
            # a second one meanwhile would call this again, inside itself, and wait for its own lock
            self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_IGN)

        with (
            mock.patch.object(N, "refuse_cloud", side_effect=look) as refuse,
            mock.patch.object(N, "wall_localhost", side_effect=look) as wall,
            self.assertRaises(SystemExit) as end,
        ):
            N.leave(signal.SIGTERM, None)
        self.assertEqual(
            (end.exception.code, refuse.call_count, wall.call_count), (0, 1, 1)
        )
        self.assertIn(
            "    signal.signal(signal.SIGTERM, leave)\n", Path(N.__file__).read_text()
        )

    def test_the_relay_and_the_probe_refuse_the_same_addresses(self) -> None:
        go = Path(TOOLS).parents[1] / "go/internal/netprobe/policy.go"
        if not go.is_file():
            self.skipTest("an installed kit carries no Go source")
        text = go.read_text()

        def of(name: str) -> set[str]:
            line = next(x for x in text.splitlines() if x.startswith(f"\t{name} "))
            return {a.removesuffix("/128") for a in re.findall(r'"([^"]+)"', line)}

        self.assertEqual(of("metadataV4"), set(FL.CLOUD_V4))
        self.assertEqual(of("metadataV6"), set(FL.CLOUD_V6))


if __name__ == "__main__":
    unittest.main()
