"""lab 5 r34: install.sh's kernel floors. fs.inotify.max_user_instances is raised (the default 128 ran out at 22 devices:
later devices' watches failed and their displays fell back to the 60 Hz clock), and the sysctl file keeps every floor, so
adding one on an upgrade never drops an older line. The block is extracted and run with a fake sysctl and stub ok/doit."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "kit" / "install.sh"


def block() -> str:
    s = INSTALL.read_text()
    i = s.index("SYSCTL_FILE=/etc/sysctl.d/60-frostline.conf")
    j = s.index("# ---- preflight result:", i)
    k = s.rindex("\nif ", j, s.index('  doit "Kernel settings', j))
    e = s.index("# ---- 4. the account and lingering", k)
    return s[i:j] + s[k:e]


class Floors(unittest.TestCase):
    floors = {
        "fs.inotify.max_user_watches": 262144,
        "vm.max_map_count": 1048576,
        "kernel.pid_max": 4194304,
        "fs.inotify.max_user_instances": 8192,
    }

    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.conf = root / "60-frostline.conf"
        self.live = root / "live.json"
        self.override = root / "99-local.conf"
        fake = root / "sysctl"
        fake.write_text("""#!/usr/bin/env python3
import json
import sys
from pathlib import Path

root = Path(__file__).parent
live = root / 'live.json'
values = json.loads(live.read_text())
with (root / 'calls.log').open('a') as log:
    log.write(' '.join(sys.argv[1:]) + '\\n')
if sys.argv[1] in ('--system', '-p', '--load'):
    sys.exit(99)  # replays every drop-in on the box: the installer must never do this
elif sys.argv[1] == '-w':
    key, _, value = sys.argv[2].partition('=')
    values[key] = int(value)
    live.write_text(json.dumps(values))
else:
    print(values.get(sys.argv[2], 0))
""")
        fake.chmod(0o755)
        owner = (
            root / "owner"
        )  # whose file a setting is: `owners` has the uid, and no file there is root's own machine
        owner.write_text(
            '#!/bin/sh\ncat "$(dirname "$0")/owners" 2>/dev/null || echo 0\n'
        )
        owner.chmod(0o755)
        self.calls = root / "calls.log"
        self.root = root
        self.env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}")

    def install(self) -> subprocess.CompletedProcess[str]:
        script = (
            'ok() { :; }\nwarn() { printf "%s\\n" "$*"; }\nbad() { printf "FAIL %s\\n" "$*"; }\n'
            'doit() { shift; echo DOIT; "$@" || exit 1; }\n'
            + block()
            .replace("/etc/sysctl.d/60-frostline.conf", str(self.conf))
            .replace(
                "SYSCTL_DIRS=(/etc/sysctl.d /run/sysctl.d /usr/local/lib/sysctl.d /usr/lib/sysctl.d /lib/sysctl.d)",
                f"SYSCTL_DIRS=({self.root})",
            )
            .replace(
                "SYSCTL_CONF=/etc/sysctl.conf",
                "SYSCTL_CONF=%s" % (self.root / "sysctl.conf"),
            )
            .replace("PROC_SYS=/proc/sys", f"PROC_SYS={self.root / 'proc-sys'}")
            .replace("stat -c %u --", f"{self.root / 'owner'}")
        )
        return subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            timeout=30,
            env=self.env,
        )

    def live_values(self) -> dict[str, int]:
        return json.loads(self.live.read_text())

    def calls_made(self) -> list[str]:
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def assert_no_replay(self) -> None:
        for call in self.calls_made():
            self.assertFalse(call.startswith(("--system", "-p", "--load")), call)

    def test_instances_raised_and_unrelated_lines_preserved_on_upgrade(self) -> None:
        self.live.write_text(
            json.dumps(dict(self.floors, **{"fs.inotify.max_user_instances": 128}))
        )
        existing = "# Local queue tuning\nfs.inotify.max_queued_events = 32768\n"
        self.conf.write_text(existing)
        out = self.install()
        self.assertEqual(out.returncode, 0, out.stderr)
        conf = self.conf.read_text()
        self.assertIn(existing, conf)
        for key, value in self.floors.items():
            self.assertIn(f"{key} = {value}", conf)
        self.assertEqual(self.live_values()["fs.inotify.max_user_instances"], 8192)
        self.assertEqual(
            [c for c in self.calls_made() if c.startswith("-w")],
            ["-w fs.inotify.max_user_instances=8192"],
        )
        self.assertIn(
            "raised fs.inotify.max_user_instances from 128 to 8192", out.stdout
        )
        self.assert_no_replay()
        before = self.conf.stat().st_ino
        rerun = self.install()
        self.assertEqual(rerun.returncode, 0, rerun.stderr)
        self.assertNotIn("DOIT", rerun.stdout)
        self.assertEqual(self.conf.stat().st_ino, before)
        self.assertEqual(self.conf.read_text(), conf)

    def test_settings_of_the_machine_around_a_container_are_named_with_the_command(
        self,
    ) -> None:
        (self.root / "owners").write_text("65534\n")
        self.live.write_text(
            json.dumps(
                dict(
                    self.floors,
                    **{"fs.inotify.max_user_instances": 128, "fs.leases-enable": 1},
                )
            )
        )
        out = self.install().stdout
        self.assertIn("FAIL host settings", out)
        self.assertIn(
            f"printf '%s\\n' fs.inotify.max_user_instances=8192 fs.leases-enable=0 | sudo tee {self.conf}",
            out,
        )

    def test_a_container_whose_machine_is_set_up_goes_on(self) -> None:
        (self.root / "owners").write_text("65534\n")
        self.live.write_text(json.dumps(dict(self.floors, **{"fs.leases-enable": 0})))
        self.assertNotIn("FAIL", self.install().stdout)

    def test_an_ordinary_machine_is_not_asked(self) -> None:
        self.live.write_text(json.dumps({"fs.leases-enable": 1}))
        out = self.install()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("FAIL", out.stdout)

    def test_a_higher_value_in_force_is_kept(self) -> None:
        self.live.write_text(json.dumps({"fs.inotify.max_user_watches": 524288}))
        self.assertEqual(self.install().returncode, 0)
        self.assertIn("fs.inotify.max_user_watches = 524288", self.conf.read_text())

    def test_runtime_only_raise_is_persisted(self) -> None:
        self.live.write_text(json.dumps(self.floors))
        self.conf.write_text("# Old install\nfs.inotify.max_user_instances = 128\n")
        out = self.install()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("fs.inotify.max_user_instances = 8192", self.conf.read_text())
        self.assertNotIn("fs.inotify.max_user_instances = 128", self.conf.read_text())
        self.assertNotIn("DOIT", self.install().stdout)

    def test_later_drop_in_overriding_floor_is_reported(self) -> None:
        self.live.write_text(
            json.dumps(dict(self.floors, **{"fs.inotify.max_user_instances": 128}))
        )
        self.override.write_text("fs.inotify.max_user_instances = 256\n")
        out = self.install()
        # the floors are in force now (a hosted CI runner never reboots): the install goes on and names the line
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.live_values()["fs.inotify.max_user_instances"], 8192)
        self.assertIn("sysctl after a reboot", out.stdout)
        self.assertIn(
            f"{self.override}:1: fs.inotify.max_user_instances = 256", out.stdout
        )

    def test_satisfied_live_floors_leave_other_owners_settings_alone(self) -> None:
        """Reproduced: live floors met, an unrelated live queue limit of 65536 and a drop-in saying 32768. The old code
        ran sysctl --system and the live queue limit dropped to 32768."""
        self.live.write_text(
            json.dumps(dict(self.floors, **{"fs.inotify.max_queued_events": 65536}))
        )
        self.override.write_text("fs.inotify.max_queued_events = 32768\n")
        self.conf.write_text("fs.inotify.max_user_instances = 128\n")
        out = self.install()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.live_values()["fs.inotify.max_queued_events"], 65536)
        self.assertIn("fs.inotify.max_user_instances = 8192", self.conf.read_text())
        self.assertEqual([c for c in self.calls_made() if c.startswith("-w")], [])
        self.assert_no_replay()
        self.assertEqual(
            self.override.read_text(), "fs.inotify.max_queued_events = 32768\n"
        )

    def test_only_keys_below_their_floor_are_written(self) -> None:
        live = dict(
            self.floors,
            **{
                "fs.inotify.max_user_instances": 128,
                "fs.inotify.max_queued_events": 65536,
            },
        )
        self.live.write_text(json.dumps(live))
        self.override.write_text("fs.inotify.max_queued_events = 32768\n")
        out = self.install()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(
            [c for c in self.calls_made() if c.startswith("-w")],
            ["-w fs.inotify.max_user_instances=8192"],
        )
        self.assertEqual(self.live_values()["fs.inotify.max_queued_events"], 65536)
        self.assert_no_replay()

    def test_dev_null_mask_is_refused_and_kept(self) -> None:
        """Reproduced: 60-frostline.conf as a /dev/null mask was replaced by a regular file."""
        self.live.write_text(json.dumps(self.floors))
        self.conf.symlink_to("/dev/null")
        out = self.install()
        self.assertNotEqual(out.returncode, 0)
        self.assertTrue(self.conf.is_symlink())
        self.assertEqual(os.readlink(self.conf), "/dev/null")
        self.assertIn("symlink to /dev/null", out.stderr)
        self.assertIn("fs.inotify.max_user_instances = 8192", out.stderr)
        self.assertEqual([c for c in self.calls_made() if not c.startswith("-n ")], [])

    def test_admin_config_symlink_is_refused_and_kept(self) -> None:
        """Reproduced: a link to a separate admin file was replaced by a regular file."""
        self.live.write_text(
            json.dumps(dict(self.floors, **{"fs.inotify.max_user_instances": 128}))
        )
        target = self.root / "admin-sysctl.conf"
        text = "# admin owned\nfs.inotify.max_user_instances = 128\n"
        target.write_text(text)
        self.conf.symlink_to(target)
        out = self.install()
        self.assertNotEqual(out.returncode, 0)
        self.assertTrue(self.conf.is_symlink())
        self.assertEqual(os.readlink(self.conf), str(target))
        self.assertEqual(target.read_text(), text)
        self.assertIn("symlink", out.stderr)
        self.assertEqual(self.live_values()["fs.inotify.max_user_instances"], 128)
        self.assertEqual([c for c in self.calls_made() if not c.startswith("-n ")], [])

    def test_admin_symlink_that_already_holds_the_floors_is_untouched(self) -> None:
        self.live.write_text(json.dumps(self.floors))
        target = self.root / "admin-sysctl.conf"
        target.write_text("".join(f"{k} = {v}\n" for k, v in self.floors.items()))
        self.conf.symlink_to(target)
        out = self.install()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(self.conf.is_symlink())
        self.assertNotIn("DOIT", out.stdout)

    def test_directory_in_place_of_the_file_is_refused(self) -> None:
        self.live.write_text(json.dumps(self.floors))
        self.conf.mkdir()
        out = self.install()
        self.assertNotEqual(out.returncode, 0)
        self.assertTrue(self.conf.is_dir())
        self.assertIn("not a regular file", out.stderr)

    def test_fixture_with_comments_duplicates_and_other_owners_twice(self) -> None:
        self.live.write_text(
            json.dumps(
                {
                    "fs.inotify.max_user_watches": 524288,
                    "fs.inotify.max_user_instances": 128,
                    "vm.max_map_count": 1048576,
                    "kernel.pid_max": 4194304,
                    "fs.inotify.max_queued_events": 65536,
                    "kernel.printk": 4,
                }
            )
        )
        self.override.write_text(
            "# local owner\nfs.inotify.max_queued_events = 32768\n"
        )
        (self.root / "sysctl.conf").write_text("; legacy\nkernel.printk = 3\n")
        original = (
            "# Managed by the admin, edited 2024\n"
            "\n"
            "fs.inotify.max_user_instances = 128   # was the default\n"
            "; keep this one\n"
            "kernel.printk = 4\n"
            "fs.inotify.max_user_watches = 524288\n"
            "fs.inotify.max_user_watches = 1000  ; stale duplicate\n"
            "fs.inotify.max_queued_events = 32768\n"
            "#vm.max_map_count = 5\n"
        )
        self.conf.write_text(original)
        first = self.install()
        self.assertEqual(first.returncode, 0, first.stderr)
        conf = self.conf.read_text()
        for kept in (
            "# Managed by the admin, edited 2024\n",
            "; keep this one\n",
            "kernel.printk = 4\n",
            "fs.inotify.max_user_watches = 524288\n",
            "fs.inotify.max_queued_events = 32768\n",
            "#vm.max_map_count = 5\n",
        ):
            self.assertIn(kept, conf)
        self.assertIn(
            "fs.inotify.max_user_instances = 8192   # was the default\n", conf
        )
        self.assertIn("fs.inotify.max_user_watches = 524288  ; stale duplicate\n", conf)
        self.assertEqual(
            self.override.read_text(),
            "# local owner\nfs.inotify.max_queued_events = 32768\n",
        )
        self.assertEqual(self.live_values()["fs.inotify.max_queued_events"], 65536)
        self.assertEqual(self.live_values()["kernel.printk"], 4)
        self.assertEqual(self.live_values()["fs.inotify.max_user_instances"], 8192)
        self.calls.unlink()
        second = self.install()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertNotIn("DOIT", second.stdout)
        self.assertEqual(self.conf.read_text(), conf)
        self.assertEqual([c for c in self.calls_made() if c.startswith("-w")], [])
        self.assert_no_replay()


if __name__ == "__main__":
    unittest.main()
