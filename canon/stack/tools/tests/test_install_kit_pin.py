"""SEC pre-flip sweep row 4: a release installer installs only the kit it was released with. The canary build pins the kit's
name and sha256 into install-<release>.sh (canon/stack/kit/pin_kit.py) before SHA256SUMS is made, so the signed SHA256SUMS
vouches for the installer and the installer for the kit: a tampered kit, another kit beside it or one given with --kit is
refused, and an unpinned installer (a kit build's own) keeps picking the newest kit beside it."""

import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parents[2] / "kit"
INSTALL = (KIT_DIR / "install.sh").read_text()
_spec = importlib.util.spec_from_file_location("pin_kit", KIT_DIR / "pin_kit.py")
assert _spec is not None and _spec.loader is not None
pin_kit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pin_kit)


def shell_function(text: str, name: str) -> str:
    i = text.index(f"{name}() {{")
    return text[i : text.index("\n}\n", i) + 3]


def kit_choice(text: str) -> str:
    """the pin lines, the default-kit choice and the archive checks of install.sh TEXT, as one script to run"""
    pins = "".join(re.findall(r"^KIT_PIN_(?:NAME|SHA256)=.*\n", text, re.M))
    installed = text.index(
        'PREFIX/install")" ]; then KIT='
    )  # the line before: a run from the installed kit
    i = text.index("\nif ", installed) + 1
    choice = text[i : text.index("\nfi\n", i) + 4]
    j = text.index("OTHERS_CAN_WRITE_PY='")
    found = re.search(r"^others_can_write\(\) \{.*\}\n", text, re.M)
    assert found is not None
    return (
        pins
        + choice
        + text[j : text.index("\n'\n", j) + 3]
        + found.group(0)
        + shell_function(text, "on_exit")
        + shell_function(text, "private_kit_copy")
        + shell_function(text, "pinned_kit")
    )


def archive_branch(text: str) -> str:
    """install.sh's own test of a kit archive, the line that decides whether it is read"""
    found = re.search(
        r'^elif \[ -n "\$KIT" \]; then\n  KIT_FROM=\$KIT\n  (if .*; then)$', text, re.M
    )
    assert found is not None, "install.sh has no kit archive branch"
    return found.group(1)


class KitPin(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.release = self.t / "release"
        self.release.mkdir()
        self.kit = self.release / "frostline-kit-canon4.40.1.tar"
        self.kit.write_bytes(b"the released kit")
        self.installer = self.release / "install-canon4.40.1.sh"
        shutil.copyfile(KIT_DIR / "install.sh", self.installer)
        for p in (self.kit, self.installer):
            os.chmod(p, 0o644)

    def install(
        self, kit: str = "", installer: Path | None = None, wrap: str = ""
    ) -> subprocess.CompletedProcess[str]:
        """the installer's kit choice and checks as install.sh runs them, from the folder the release was downloaded to;
        WRAP runs after install.sh's functions are defined (to wrap one of them). With --force (FORCE=1) a refused kit only
        counts as a FAIL line and the install goes on (`CONTINUED`) unless the check itself stops it."""
        text = (installer or self.installer).read_text()
        script = (
            "set -euo pipefail\n"
            'bad() { echo "BAD $1: $2"; }\n'
            + "FORCE=1\n"
            + f"KIT='{kit}'\n"
            + kit_choice(text)
            + wrap
            + "KIT_FROM=$KIT\n"
            + archive_branch(text)
            + ' echo "INSTALLS $KIT_FROM: $(cat -- "$KIT")"; fi\n'
            + "echo CONTINUED\n"
        )
        env = {k: v for k, v in os.environ.items() if k != "SUDO_UID"}
        return subprocess.run(
            ["bash", "-c", script, str(self.installer)],
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        )

    def pinned(self) -> None:
        pin_kit.pin(self.installer, self.kit)

    def test_the_pinned_kit_installs(self) -> None:
        self.pinned()
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(
            r.stdout.strip(), f"INSTALLS {self.kit}: the released kit\nCONTINUED"
        )

    def test_a_tampered_kit_is_refused(self) -> None:
        self.pinned()
        self.kit.write_bytes(b"the released kit, changed")
        r = self.install()
        self.assertNotIn("INSTALLS", r.stdout)
        self.assertIn(
            f"BAD kit: {self.kit} is not the kit this installer was released with",
            r.stdout,
        )

    def test_another_kit_stops_the_install_also_with_force(self) -> None:
        """SEC-3133 F1: install.sh's FAIL gate lets --force go on; a kit that is not the pinned one never does"""
        self.pinned()
        self.kit.write_bytes(b"the released kit, changed")
        r = self.install()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertNotIn("CONTINUED", r.stdout)

    def test_the_pin_is_checked_on_the_copy_that_is_read(self) -> None:
        """SEC-3133 F4: the sha256 is of the installer's private copy, taken before the check, not of the named file"""
        self.pinned()
        good = self.kit.read_bytes()
        self.kit.write_bytes(b"the released kit, changed")
        restore = (  # the named file turns back into the released kit once the copy is taken
            'eval "orig_$(declare -f private_kit_copy)"\n'
            f"private_kit_copy() {{ orig_private_kit_copy \"$@\" && printf '%s' '{good.decode()}' > \"$KIT_FROM\"; }}\n"
        )
        r = self.install(wrap=restore)
        self.assertNotIn("INSTALLS", r.stdout, "the copy holds the changed kit")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.kit.write_bytes(good)
        swap = (  # the named file changes after the check: what is read is the copy that was checked
            'eval "orig_$(declare -f pinned_kit)"\n'
            'pinned_kit() { orig_pinned_kit "$@" && printf swapped > "$KIT_FROM"; }\n'
        )
        r = self.install(wrap=swap)
        self.assertIn(f"INSTALLS {self.kit}: the released kit", r.stdout)

    def test_an_unlisted_kit_beside_the_installer_is_never_picked(self) -> None:
        """the newest kit in the folder is what an unpinned installer takes: a pinned one takes only its own"""
        self.pinned()
        newer = self.release / "frostline-kit-canon9.9.9.tar"
        newer.write_bytes(b"a planted kit")
        later = self.kit.stat().st_mtime + 60
        os.utime(newer, (later, later))
        r = self.install()
        self.assertIn(f"INSTALLS {self.kit}: the released kit", r.stdout)
        self.kit.unlink()
        r = self.install()
        self.assertNotIn(
            "INSTALLS",
            r.stdout,
            "a missing pinned kit is never replaced by another one",
        )

    def test_another_kit_given_with_kit_is_refused(self) -> None:
        self.pinned()
        other = self.t / "frostline-kit-canon4.40.1.tar"
        other.write_bytes(b"another kit of the same name")
        r = self.install(kit=str(other))
        self.assertNotIn("INSTALLS", r.stdout)
        self.assertIn("is not the kit this installer was released with", r.stdout)

    def test_an_unpinned_installer_takes_the_newest_kit_beside_it(self) -> None:
        newer = self.release / "frostline-kit-canon4.40.2.tar"
        newer.write_bytes(b"a newer kit")
        later = self.kit.stat().st_mtime + 60
        os.utime(newer, (later, later))
        r = self.install()
        self.assertIn(f"INSTALLS {newer}: a newer kit", r.stdout)


class PinKit(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.installer = self.t / "install-canon4.40.1.sh"
        shutil.copyfile(KIT_DIR / "install.sh", self.installer)
        self.kit = self.t / "frostline-kit-canon4.40.1.tar"
        self.kit.write_bytes(b"kit")

    def test_install_sh_ships_unpinned(self) -> None:
        self.assertIsNone(pin_kit.read_pin(INSTALL))
        for line in pin_kit.EMPTY:
            self.assertEqual(INSTALL.count(line), 1, line)

    def test_it_pins_once_and_read_pin_reads_it(self) -> None:
        pin_kit.pin(self.installer, self.kit)
        self.assertEqual(
            pin_kit.read_pin(self.installer.read_text()),
            (self.kit.name, hashlib.sha256(b"kit").hexdigest()),
        )
        with self.assertRaisesRegex(SystemExit, "no empty kit pin lines"):
            pin_kit.pin(self.installer, self.kit)

    def test_it_refuses_what_is_not_install_sh_or_a_kit_archive(self) -> None:
        other = self.t / "other.sh"
        other.write_text("#!/bin/bash\n")
        with self.assertRaisesRegex(SystemExit, "no empty kit pin lines"):
            pin_kit.pin(other, self.kit)
        odd = self.t / "kit name.tar"
        odd.write_bytes(b"kit")
        with self.assertRaisesRegex(SystemExit, "not a kit archive name"):
            pin_kit.pin(self.installer, odd)
        self.assertIsNone(pin_kit.read_pin(self.installer.read_text()))

    def test_pinned_gives_the_bytes_pin_writes(self) -> None:
        """canon/ci/release_checks.py compares a release's installer with `pinned` of the commit's install.sh"""
        digest = hashlib.sha256(b"kit").hexdigest()
        pin_kit.pin(self.installer, self.kit)
        self.assertEqual(
            self.installer.read_text(), pin_kit.pinned(INSTALL, self.kit.name, digest)
        )
        self.assertEqual(
            len(self.installer.read_text()), len(INSTALL) + len(self.kit.name) + 64
        )

    def test_two_pins_read_as_none(self) -> None:
        line = f'KIT_PIN_NAME="{self.kit.name}"\nKIT_PIN_SHA256="{"a" * 64}"\n'
        self.assertIsNone(pin_kit.read_pin(line * 2))


if __name__ == "__main__":
    unittest.main()
