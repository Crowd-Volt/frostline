"""frostline update hands root one pinned kit archive: root copies the archive it was given (no more than the size checked) into a
folder of its own, runs nothing unless the copy has the sha256 taken when the archive was copied in (or the --sha256 given), and
runs that copy's own install/install.sh with --kit set to the copy. A kit holds files, folders and links only, and root's unpack
leaves no setuid or setgid bit. Runs unprivileged: the root command runs without sudo, and install.sh's parts run with stubs."""

import hashlib
import io
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]
INSTALL = TOOLS.parent / "kit/install.sh"
sys.path.insert(0, str(TOOLS))
import frostline_update as update  # noqa: E402

# what the kit's installer records: its own path, its arguments, and the sha256 of the archive it was given as --kit
RECORD = """#!/bin/bash
kit=""; prev=""; for a in "$@"; do [ "$prev" = --kit ] && kit=$a; prev=$a; done
{ echo "self=$0"; echo "args=$*"; echo "kit_sha=$(sha256sum < "$kit" | cut -d' ' -f1)"
  echo "kit_magic=$(od -An -tx1 -N4 -- "$kit" | tr -d '[:space:]')"; } > "@LOG@"
"""

# the option parser of an installer from before this change: an option it does not know ends it with exit 2
OLD_PARSER = """#!/bin/bash
while [ $# -gt 0 ]; do
  case "$1" in
    --yes|--keep-prev|--no-prewarm|--lab-validation) ;;
    --kit|--user|--prefix|--state) shift ;;
    *) echo "install.sh: unknown option $1 (see --help)" >&2; exit 2 ;;
  esac; shift
done
echo ran > "@LOG@"
"""


def kit_bytes(installer: str, extra: bytes = b"") -> bytes:
    """a tar holding ./install/install.sh (and a file whose bytes are EXTRA)"""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as t:
        for name, data in (
            ("./install/install.sh", installer.encode()),
            ("./stack/extra", extra),
        ):
            ti = tarfile.TarInfo(name)
            ti.size, ti.mode = len(data), 0o755
            t.addfile(ti, io.BytesIO(data))
    return out.getvalue()


def record(log: Path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in log.read_text().splitlines())


class PinnedRun(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.log = self.t / "ran"
        self.archive = self.t / "work/kit.tar"
        self.archive.parent.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write_kit(self, installer: str, extra: bytes = b"") -> tuple[int, str]:
        data = kit_bytes(installer.replace("@LOG@", str(self.log)), extra)
        self.archive.write_bytes(data)
        return len(data), hashlib.sha256(data).hexdigest()

    def run_pinned(
        self, size: int, sha: str, *args: str
    ) -> subprocess.CompletedProcess[str]:
        argv = update.pinned_install_argv(self.archive, size, sha, *args)
        return subprocess.run(argv, capture_output=True, text=True, timeout=60)

    def test_root_runs_the_installer_of_its_own_copy_of_the_checked_kit(
        self,
    ) -> None:
        size, sha = self.write_kit(RECORD)
        r = self.run_pinned(size, sha, "--yes", "--keep-prev")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = record(self.log)
        own = Path(got["self"]).parent
        self.assertRegex(str(own), r"^/var/tmp/frostline-update\.\w{8}$")
        self.assertEqual(got["args"], f"--kit {own}/kit.tar --yes --keep-prev")
        self.assertEqual(got["kit_sha"], sha)
        self.assertFalse(own.exists())  # root's folder is gone once the installer ends

    def test_an_archive_changed_after_the_check_never_runs(self) -> None:
        size, sha = self.write_kit(RECORD)
        changed, _ = self.write_kit(RECORD, extra=b"other")
        self.assertEqual(changed, size)  # same length: only the hash tells them apart
        r = self.run_pinned(size, sha, "--yes")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the kit archive changed after it was checked", r.stderr)
        self.assertFalse(self.log.exists())

    def test_no_more_than_the_checked_size_is_read(self) -> None:
        size, sha = self.write_kit(RECORD)
        with self.archive.open(
            "ab"
        ) as f:  # grown after the check: root copies the checked bytes only
            f.write(b"\0" * 4096)
        r = self.run_pinned(size, sha, "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(record(self.log)["kit_sha"], sha)

    @unittest.skipUnless(shutil.which("zstd"), "zstd is not installed")
    def test_a_compressed_kit_is_unpacked_from_roots_copy(self) -> None:
        self.write_kit(RECORD)
        plain = self.archive.read_bytes()
        subprocess.run(["zstd", "-qf", "--rm", str(self.archive)], check=True)
        Path(str(self.archive) + ".zst").rename(self.archive)
        data = self.archive.read_bytes()
        r = self.run_pinned(len(data), hashlib.sha256(data).hexdigest(), "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = record(self.log)
        self.assertEqual(got["kit_sha"], hashlib.sha256(plain).hexdigest())
        self.assertNotEqual(got["kit_magic"], "28b52ffd")

    def test_an_installer_from_before_this_change_takes_the_arguments(self) -> None:
        size, sha = self.write_kit(OLD_PARSER)
        r = self.run_pinned(size, sha, "--yes", "--keep-prev", "--user", "me")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.log.read_text(), "ran\n")


class InstalledUpdatePin(unittest.TestCase):
    """installed_update hands root the hash taken while the archive was copied in (or --sha256), never one taken later"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.log = self.t / "ran"
        self.src = self.t / "frostline-kit.tar"
        self.work = self.t / "work"
        self.work.mkdir(mode=0o700)
        self.src.write_bytes(kit_bytes(RECORD.replace("@LOG@", str(self.log))))
        self.sha = hashlib.sha256(self.src.read_bytes()).hexdigest()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def update(self, sha256: str | None, validate: object) -> list[str]:
        handed: list[list[str]] = []

        def root(argv: list[str], interactive: bool) -> int:
            handed.append(argv)
            return subprocess.run(argv, capture_output=True, timeout=60).returncode

        args = SimpleNamespace(
            src=str(self.src),
            sha256=sha256,
            list=False,
            rollback=False,
            no_warm=False,
            lab_validation=False,
        )
        with (
            patch.object(update.tempfile, "mkdtemp", return_value=str(self.work)),
            patch.object(update, "validate_kit", side_effect=validate),
            patch.object(update, "installer_supports_keep_prev", return_value=True),
            patch.object(update, "refuse_devices_up", return_value=None),
            patch.object(update, "_warm_installed", return_value={}),
            patch.object(update, "_account", return_value="me"),
            patch.object(update, "_root", side_effect=root),
            # a refused hand-off restarts first setups: not this test's
            patch.object(update, "first_setup_again"),
        ):
            try:
                update.installed_update(args, self.t / "current")
            except update.UpdateError:
                pass
        self.assertEqual(len(handed), 1)
        return handed[0]

    def test_the_pin_is_the_hash_taken_when_the_archive_was_copied_in(self) -> None:
        def rewrite_after_copy_in(tar: Path) -> dict[str, str]:
            data = kit_bytes(RECORD.replace("@LOG@", str(self.log)), b"other")
            Path(tar).write_bytes(
                data
            )  # another process of the account, after the copy and before the checks
            return {"content_sha256": "x"}

        argv = self.update(None, rewrite_after_copy_in)
        self.assertEqual(argv[6], self.sha)
        self.assertFalse(self.log.exists())  # root refused the rewritten archive

    def test_the_pin_is_the_sha256_the_user_gave(self) -> None:
        argv = self.update(self.sha.upper(), lambda tar: {"content_sha256": "x"})
        self.assertEqual(
            argv[4:7],
            [str(self.work / "kit.tar"), str(self.src.stat().st_size), self.sha],
        )
        self.assertEqual(record(self.log)["kit_sha"], self.sha)


def shell_fn(name: str) -> str:
    m = re.search(rf"^{name}\(\) \{{.*?\}}\n", INSTALL.read_text(), re.S | re.M)
    assert m, f"{name} not found in install.sh"
    return m.group(0)


def special_kit(path: Path, special: bool) -> None:
    with tarfile.open(path, "w") as t:
        kinds = [
            ("./d", tarfile.DIRTYPE),
            ("./d/f", tarfile.REGTYPE),
            ("./d/h", tarfile.LNKTYPE),
            ("./d/l", tarfile.SYMTYPE),
        ]
        if special:
            kinds += [("./d/fifo", tarfile.FIFOTYPE), ("./d/tty", tarfile.CHRTYPE)]
        for name, kind in kinds:
            ti = tarfile.TarInfo(name)
            ti.type, ti.mode = kind, 0o755
            ti.linkname = {tarfile.LNKTYPE: "./d/f", tarfile.SYMTYPE: "f"}.get(kind, "")
            t.addfile(ti, io.BytesIO(b"") if kind == tarfile.REGTYPE else None)


class KitMembers(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_update_refuses_a_kit_with_device_nodes_or_fifos(self) -> None:
        kit = self.t / "kit.tar"
        special_kit(kit, special=True)
        with self.assertRaisesRegex(
            update.UpdateError, r"not files, folders or links \(\./d/fifo, \./d/tty\)"
        ):
            update.validate_kit(kit)

    def test_files_folders_and_links_pass_the_member_check(self) -> None:
        kit = self.t / "kit.tar"
        special_kit(kit, special=False)
        with self.assertRaisesRegex(update.UpdateError, "not a Frostline kit tarball"):
            update.validate_kit(kit)  # past the member check, to the key files

    def test_the_installer_names_the_special_members(self) -> None:
        for special in (True, False):
            kit = self.t / f"kit-{special}.tar"
            special_kit(kit, special)
            r = subprocess.run(
                [
                    "bash",
                    "-c",
                    shell_fn("kit_special_members") + 'kit_special_members "$1"',
                    "_",
                    str(kit),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            names = [line.split()[-1] for line in r.stdout.splitlines()]
            self.assertEqual(names, ["./d/fifo", "./d/tty"] if special else [])

    def test_the_installer_refuses_such_a_kit_before_anything_changes(self) -> None:
        kit = self.t / "frostline-kit-x.tar"
        special_kit(kit, special=True)
        r = subprocess.run(
            [
                "bash",
                str(INSTALL),
                "--check",
                "--kit",
                str(kit),
                "--prefix",
                "/opt/frostline-kit-fixture",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertRegex(
            r.stdout,
            r"has members that are not files, folders or links: p.*\./d/fifo; c.*\./d/tty",
        )

    def test_the_unpacked_kit_keeps_no_setuid_or_setgid_bit(self) -> None:
        m = re.search(
            r"doit \"Unpack \$KITS/\$KIT_ID\" bash -c '\n(.*?)\n    ' _ ",
            INSTALL.read_text(),
            re.S,
        )
        assert m, "stage_kit's unpack not found in install.sh"
        stubs = self.t / "bin"
        stubs.mkdir()
        # tar as root keeps the archive's modes: the stub makes the setuid file and setgid folder an archive could carry
        (stubs / "tar").write_text(
            '#!/bin/sh\nwhile [ "$1" != -C ]; do shift; done\n'
            'printf x > "$2/tool"; chmod 6755 "$2/tool"; mkdir "$2/shared"; chmod 2775 "$2/shared"\n'
        )
        (stubs / "chown").write_text("#!/bin/sh\n")
        for f in ("tar", "chown"):
            os.chmod(stubs / f, 0o755)
        dest = self.t / "kits/x.partial"
        dest.parent.mkdir()
        r = subprocess.run(
            ["bash", "-c", m.group(1), "_", str(dest), "kit.tar"],
            capture_output=True,
            text=True,
            timeout=30,
            env={**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}"},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        for p in (dest / "tool", dest / "shared"):
            self.assertEqual(p.stat().st_mode & (stat.S_ISUID | stat.S_ISGID), 0, p)
        self.assertEqual(stat.S_IMODE((dest / "tool").stat().st_mode), 0o755)


if __name__ == "__main__":
    unittest.main()
