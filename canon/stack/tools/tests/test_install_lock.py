"""install.sh's installers' lock: flock(2) takes an exclusive lock on a read-only descriptor, so the lock must live where only
root can open it, or any account can hold it and make every install and update refuse. A wait for it names the holder."""

import re
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "kit/install.sh"


def install_text() -> str:
    return INSTALL.read_text()


def fn(name: str) -> str:
    m = re.search(rf"^{name}\(\) *\{{[^\n]*\n.*?^\}}\n", install_text(), re.S | re.M)
    assert m, f"{name} not found in install.sh"
    return m.group(0)


def bash(script: str, timeout: float = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=timeout
    )


class LockFolder(unittest.TestCase):
    def setUp(self) -> None:
        self.t = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dir = self.t / "frostline-install.d"

    def open_lock(self) -> subprocess.CompletedProcess[str]:
        return bash(
            f"set -u\numask 022\nINSTALL_LOCK_DIR={self.dir}\n{fn('open_install_lock')}"
            'open_install_lock && echo "fd=$install_lock umask=$(umask)"\n'
        )

    def test_the_lock_is_in_a_folder_only_its_owner_can_enter(self) -> None:
        r = self.open_lock()
        self.assertIn("fd=", r.stdout, r.stderr)
        self.assertIn("umask=0022", r.stdout)  # the caller's umask is back
        self.assertEqual(stat.S_IMODE(self.dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.dir / "lock").stat().st_mode), 0o600)

    def test_a_folder_open_to_others_is_refused(self) -> None:
        self.dir.mkdir(mode=0o755)
        self.dir.chmod(0o755)
        r = self.open_lock()
        self.assertNotIn("fd=", r.stdout)
        self.assertIn("is not a folder of root's own with mode 0700", r.stderr)
        self.assertFalse((self.dir / "lock").exists())

    def test_a_link_in_place_of_the_folder_is_refused(self) -> None:
        target = self.t / "elsewhere"
        target.mkdir(mode=0o700)
        self.dir.symlink_to(target)
        r = self.open_lock()
        self.assertNotIn("fd=", r.stdout)
        self.assertFalse((target / "lock").exists())

    def test_every_lock_site_uses_the_folder(self) -> None:
        t = install_text()
        self.assertNotIn("/run/frostline-install.lock", t)
        self.assertEqual(len(re.findall(r"exec \{install_lock\}>>", t)), 1)
        # an install, --first-setup-again and --runtime
        self.assertEqual(t.count("open_install_lock || exit"), 3)


class WaitSaysOnWhom(unittest.TestCase):
    def test_first_setup_again_names_the_holder_while_it_waits(self) -> None:
        t = install_text()
        i = t.index('if [ "$MODE" = first-setup ]; then')
        block = t[i : t.index("\nfi\n", i) + 4]
        with tempfile.TemporaryDirectory() as d:
            lock_dir = Path(d, "frostline-install.d")
            lock_dir.mkdir(mode=0o700)
            (lock_dir / "lock").touch()
            holder = subprocess.Popen(
                ["flock", "-x", str(lock_dir / "lock"), "sleep", "2"]
            )
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:  # until flock holds it
                    probe = bash(f'exec 9>>"{lock_dir}/lock"; flock -n 9 || echo held')
                    if "held" in probe.stdout:
                        break
                    time.sleep(0.05)
                r = bash(
                    f"set -u\nMODE=first-setup\nINSTALL_LOCK_DIR={lock_dir}\n"
                    "id() { echo 0; }\nfirst_setup_again() { echo STARTED; }\n"
                    f"{fn('open_install_lock')}{fn('install_lock_holder')}{block}"
                )
            finally:
                holder.wait(10)
        self.assertIn("STARTED", r.stdout, r.stderr)
        m = re.search(r"waiting for the install lock \(held by pid (\d+)", r.stderr)
        self.assertIsNotNone(m, r.stderr)
        assert m is not None
        # the flock(1) process or the sleep it runs: both hold the one open file description
        self.assertIn(int(m.group(1)), {holder.pid} | children(holder.pid))


def children(pid: int) -> set[int]:
    try:
        return {
            int(c) for c in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
        }
    except OSError:
        return set()


if __name__ == "__main__":
    unittest.main()
