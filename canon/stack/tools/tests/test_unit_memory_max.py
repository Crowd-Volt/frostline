"""12-01 canary r15: a launch unit's MemoryMax is measured where systemd-run --user puts the unit (offline; fake cgroup tree).

The core's own unit (frostline-core.service, MemoryMax=3G) is not an ancestor of the unit a launch creates: the user manager's
app.slice is. A caller inside the core's cgroup used to read 3 GiB as the host's limit, so every launch unit (the shared-cache
build of a new key among them) was held at the 4 GiB floor and killed by the kernel."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_config as FC  # noqa: E402

GIB = 1 << 30
REAL_READ_TEXT = Path.read_text


def read_text(self: Path, *args: object, **kwargs: object) -> str:
    if str(self) == "/proc/meminfo":
        return f"MemTotal:       {32 * GIB // 1024} kB\n"
    return REAL_READ_TEXT(self, *args, **kwargs)  # ty: ignore[invalid-argument-type]


class UnitMemoryMaxTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        uid = os.geteuid()
        self.app = (
            self.root / f"user.slice/user-{uid}.slice/user@{uid}.service/app.slice"
        )
        self.core = self.app / "frostline-core.service"
        self.core.mkdir(parents=True)
        (self.core / "memory.max").write_text(f"{3 * GIB}\n")

    def measure(self, caller: Path) -> tuple[dict, int]:
        """memory() and unit_memory_max() for a caller whose own cgroup is CALLER, on a 32 GiB host"""
        with (
            patch.object(FC, "CGROUP_ROOT", self.root),
            patch.object(FC, "_cgroup_dir", lambda: caller),
            patch.dict(os.environ),
            patch.object(Path, "read_text", read_text),
        ):
            os.environ.pop("FROSTLINE_MEMORY_MAX", None)
            return FC.memory(), FC.unit_memory_max()

    def test_the_cores_own_limit_does_not_bound_a_launch_unit(self) -> None:
        mem, unit = self.measure(self.core)
        self.assertIsNone(mem["cgroup_max"])
        self.assertEqual(unit, 20 * GIB)

    def test_a_limit_on_the_user_manager_still_does(self) -> None:
        (self.app / "memory.max").write_text(f"{8 * GIB}\n")
        mem, unit = self.measure(self.core)
        self.assertEqual(mem["cgroup_max"], 8 * GIB)
        self.assertEqual(unit, 6 * GIB)

    def test_without_a_user_manager_cgroup_the_callers_own_chain_counts(self) -> None:
        box = self.root / "machine.slice/box.scope"
        box.mkdir(parents=True)
        (box / "memory.max").write_text(f"{5 * GIB}\n")
        (self.core / "memory.max").unlink()
        for d in (
            self.core,
            self.app,
            self.app.parent,
            self.app.parent.parent,
            self.app.parent.parent.parent,
        ):
            d.rmdir()
        mem, unit = self.measure(box)
        self.assertEqual(mem["cgroup_max"], 5 * GIB)
        self.assertEqual(unit, 4 * GIB)


if __name__ == "__main__":
    unittest.main()
