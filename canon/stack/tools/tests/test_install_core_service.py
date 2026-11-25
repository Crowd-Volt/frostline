"""The installer's handling of the box service (frostline-core).

It is held for the whole kit switch by a lock the units and the core honor, released
and started only on the new kit, with root's directories made before any device of
the new kit can start."""

import re
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[2] / "kit"
GO = Path(__file__).resolve().parents[3] / "go"
LOCK = "/etc/frostline/core-switch.lock"
INSTALL = (KIT / "install.sh").read_text()


def pos(text: str) -> int:
    i = INSTALL.find(text)
    if i < 0:
        raise AssertionError(f"install.sh lacks {text!r}")
    return i


class CoreService(unittest.TestCase):
    def test_the_core_is_held_across_the_whole_kit_switch(self) -> None:
        hold = INSTALL[
            pos("CORE_HOLD_SH='") : pos('doit "Hold the Frostline core for the switch"')
        ]
        # the lock first, then stopped, socket included, whether it was running or not (no is-active condition)
        self.assertLess(
            hold.index(f"install -o root -g root -m 0644 /dev/null {LOCK}"),
            hold.index("systemctl stop frostline-core.socket frostline-core.service"),
        )
        self.assertNotIn("is-active", hold)
        # a runtime mask in /run loses to the unit files in /etc: it is not the hold
        self.assertNotRegex(INSTALL, r"systemctl (un)?mask")
        held = pos('doit "Hold the Frostline core for the switch"')
        for later in (
            'doit "Stop the running Frostline',  # once, for an unversioned kit (root ruling 9)
            'doit "Old kit to $KITS/$OLD_ID"',
            'doit "Active kit: $PREFIX -> $KITS/$KIT_ID"',
            'doit "Restore the rollback target"',
        ):
            self.assertLess(held, pos(later), later)

    def test_both_units_and_the_core_refuse_to_start_while_the_lock_exists(
        self,
    ) -> None:
        for name in ("frostline-core.socket", "frostline-core.service"):
            unit = (KIT / "systemd" / name).read_text()
            head = unit[unit.index("[Unit]") : unit.index("\n[", unit.index("[Unit]"))]
            self.assertIn(f"ConditionPathExists=!{LOCK}", head, name)
        main = (GO / "cmd/frostline-core/main.go").read_text()
        self.assertIn(f'var SwitchLock = "{LOCK}"', main)

    def test_the_lock_is_released_only_after_the_new_units_are_written(
        self,
    ) -> None:
        units = INSTALL[pos("CORE_UNITS_SH='") :]
        units = units[: units.index("'\n")]
        self.assertLess(
            units.index('> "/etc/systemd/system/$f"'), units.index("daemon-reload")
        )
        self.assertLess(units.index("daemon-reload"), units.index(f"rm -f {LOCK}"))
        self.assertLess(
            units.index(f"rm -f {LOCK}"),
            units.index("systemctl start frostline-core.socket"),
        )
        for earlier in (
            'doit "Active kit: $PREFIX -> $KITS/$KIT_ID"',
            'doit "Restore the rollback target"',
        ):
            self.assertLess(pos(earlier), pos('doit "Frostline core service'), earlier)
        # a kit without the units releases it too; uninstall removes it
        self.assertIn(
            f'doit "Release the Frostline core switch lock" rm -f {LOCK}', INSTALL
        )
        self.assertEqual(len(re.findall(re.escape(f"rm -f {LOCK}"), INSTALL)), 2)
        self.assertIn(f"/etc/tmpfiles.d/frostline.conf {LOCK}", INSTALL)

    def test_root_directories_exist_before_any_device_starts(self) -> None:
        hold = INSTALL[
            pos("CORE_HOLD_SH='") : pos('doit "Hold the Frostline core for the switch"')
        ]
        self.assertIn("install -d -o root -g root -m 0755 /etc/frostline", hold)
        self.assertIn("d /run/frostline 0755 root root -", hold)
        self.assertIn("systemd-tmpfiles --create", hold)
        self.assertLess(
            pos('doit "Hold the Frostline core for the switch"'),
            pos('doit "Start the service user\'s manager"'),
        )

    def test_the_socket_unit_keeps_the_socket_roots(self) -> None:
        unit = (KIT / "systemd/frostline-core.socket").read_text()
        for line in (
            "SocketUser=root",
            "SocketGroup=root",
            "PassCredentials=yes",
            "DirectoryMode=0755",
        ):
            self.assertIn(line, unit)


if __name__ == "__main__":
    unittest.main()
