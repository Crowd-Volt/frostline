"""How many CPUs the tools count on: not those the machine shows, but those a limit leaves, on the container (cpu.max, a list of CPUs) or on
the phones' own group. One function for the Python tools, one in the installer, the same answers; the Go core's own is adapters/hostfacts."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import frostline_cgroup as cgroup  # noqa: E402
import frostline_config as config  # noqa: E402
import frostline_hostcheck as hostcheck  # noqa: E402

INSTALL = HERE.parents[1] / "kit/install.sh"
CASES: tuple[tuple[str, dict[str, str], str, float], ...] = (
    ("no limit", {"": "", "a": "max 100000", "a/b": "max 100000"}, "/a/b", 8),
    ("its own", {"a": "max 100000", "a/b": "250000 100000"}, "/a/b", 2.5),
    ("one above it", {"a": "300000 100000", "a/b": "max 100000"}, "/a/b", 3),
    ("the least", {"a": "200000 100000", "a/b": "600000 100000"}, "/a/b", 2),
    ("the container's own top", {"": "400000 100000"}, "/", 4),
    ("more than there are", {"a": "6400000 100000"}, "/a", 8),
    ("a sibling's", {"a": "max 100000", "b": "100000 100000"}, "/a", 8),
    ("another period", {"a": "25000 50000"}, "/a", 0.5),
    ("no such file", {}, "/a/b", 8),
    ("nonsense", {"a": "x y", "a/b": "100000"}, "/a/b", 8),
    ("a group outside the namespace", {"": "200000 100000"}, "/../../x", 2),
)


class Allowed(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def group(self, name: str, limits: dict[str, str], own: str) -> tuple[Path, Path]:
        top = self.tmp / name.replace(" ", "-") / "cgroup"
        (top / "a/b").mkdir(parents=True)
        (top / "b").mkdir()
        for rel, text in limits.items():
            if text:
                (top / rel / "cpu.max").write_text(text + "\n")
        proc = top.parent / "proc-cgroup"
        proc.write_text(f"1:name=x:/elsewhere\n0::{own}\n")
        return top, proc

    def test_the_least_limit_counts(self) -> None:
        for name, limits, own, want in CASES:
            with self.subTest(name):
                top, proc = self.group(name, limits, own)
                info = top.parent / "mountinfo"
                info.write_text(f"30 24 0:26 / {top} rw - cgroup2 cgroup2 rw\n")
                with (
                    mock.patch.object(cgroup.os, "cpu_count", return_value=8),
                    mock.patch.object(
                        cgroup.os, "sched_getaffinity", return_value=set(range(8))
                    ),
                ):
                    self.assertEqual(
                        cgroup.cpus_allowed(str(proc), str(info)), (want, 8)
                    )

    def test_a_limit_on_the_phones_or_a_list_of_cpus_counts_too(self) -> None:
        for name, limits, cpuset, runs_on, want in (
            ("nobody limits", {}, "0-7", 8, 8),
            ("the phones' slice", {"b": "300000 100000"}, "0-7", 8, 3),
            ("a list for the phones", {}, "0-1,5", 8, 3),
            ("one CPU for the phones", {}, "3", 8, 1),
            ("a list for this process", {}, "0-7", 2, 2),
            ("the least of all", {"b": "150000 100000"}, "0-3", 6, 1.5),
            ("an empty list", {}, "", 8, 8),
            ("a list that is none", {}, "all", 8, 8),
            # the usual machine: the account's own manager was not given the lists of CPUs
            ("no list", {}, None, 8, 8),
            ("no list, but a limit", {"b": "300000 100000"}, None, 8, 3),
        ):
            with self.subTest(name):
                top, proc = self.group(name, limits, "/a")
                if cpuset is not None:
                    (top / "b/cpuset.cpus.effective").write_text(cpuset + "\n")
                info = top.parent / "mountinfo"
                info.write_text(f"30 24 0:26 / {top} rw - cgroup2 cgroup2 rw\n")
                with (
                    mock.patch.object(cgroup.os, "cpu_count", return_value=8),
                    mock.patch.object(
                        cgroup.os, "sched_getaffinity", return_value=set(range(runs_on))
                    ),
                ):
                    self.assertEqual(
                        cgroup.cpus_allowed(str(proc), str(info), top / "b"), (want, 8)
                    )

    def test_the_installer_counts_the_same(self) -> None:
        found = re.search(
            r"^cpus_allowed\(\) \{\n.*?^\}\n", INSTALL.read_text(), re.M | re.S
        )
        assert found, "install.sh has no cpus_allowed function"
        for name, limits, own, want in CASES:
            with self.subTest(name):
                top, proc = self.group(name, limits, own)
                done = subprocess.run(
                    [
                        "bash",
                        "-euo",
                        "pipefail",
                        "-c",
                        found[0] + 'cpus_allowed "$@"',
                        "x",
                        str(top),
                        str(proc),
                        "8",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(
                    (done.returncode, done.stdout.strip()),
                    (0, str(int(want))),
                    done.stderr,
                )

    def test_the_installers_row_and_last_line_say_what_the_function_says(self) -> None:
        text = INSTALL.read_text()
        row = re.search(
            r'^ncpu=\$\(nproc --all\).*?^else bad "cpus"[^\n]*\n', text, re.M | re.S
        )
        assert row, "install.sh has no row about the CPUs"
        ready = re.search(r'^\[ "\$FAIL" = 0 \] && echo .*CPUs.*$', text, re.M)
        assert ready, "install.sh does not say that the machine is ready"
        (self.tmp / "nproc").write_text(
            '#!/bin/sh\n[ "$1" = --all ] && echo 32 && exit; echo "${OMP_NUM_THREADS:-${OMP_THREAD_LIMIT:-6}}"\n'
        )
        (self.tmp / "nproc").chmod(0o755)
        script = (
            'ok() { echo "ok $*"; }; warn() { echo "warn $*"; }; bad() { echo "bad $*"; }\n'
            'cpus_allowed() { echo "asked of $3" >&2; case $2 in (/proc/*) echo "$ITS_OWN" ;; (*) cat "$2" >&2; echo "$LEAVES" ;; esac; }\n'
            + row[0]
            + "FAIL=0 G= D= N= OKM= PRETTY_NAME= kv= mem= free_gb=\n"
            + ready[0]
        )
        for leaves, said in (
            ("2", "warn cpus 2 of the 32 this machine shows"),
            ("1", "warn cpus 1 of the 32 this machine shows"),
            ("6", "ok cpus 6"),
        ):
            with self.subTest(leaves):
                done = subprocess.run(
                    ["bash", "--norc", "-euo", "pipefail", "-c", script],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    env={
                        "PATH": f"{self.tmp}:{os.environ['PATH']}",
                        "ITS_OWN": "5",
                        "LEAVES": leaves,
                        "ACCOUNT_UID": "77",
                        "OMP_NUM_THREADS": "1",
                        "OMP_THREAD_LIMIT": "1",
                    },
                )
                phones = "0::/user.slice/user-77.slice/user@77.service/app.slice/app-frostline.slice"
                self.assertEqual(
                    (done.returncode, done.stderr),
                    (0, f"asked of 6\nasked of 5\n{phones}\n"),
                )
                self.assertTrue(
                    phones.endswith("/" + config.DEVICE_SLICE), "launch.py's slice"
                )
                self.assertTrue(done.stdout.startswith(said), done.stdout)
                self.assertIn(f" {leaves} CPUs", done.stdout)

    def test_doctor_asks_for_the_phones_own_group(self) -> None:
        with (
            mock.patch.object(config, "_unit_cgroup_dir", return_value=self.tmp),
            mock.patch.object(cgroup, "cpus_allowed", return_value=(3.0, 32)) as asked,
        ):
            row = hostcheck.cpus_check()
        asked.assert_called_once_with(phones=self.tmp)
        self.assertIn("3 of the 32 this machine shows", row["saw"])

    def test_doctor_says_a_limit_and_refuses_no_machine_for_it(self) -> None:
        for may, shown, status, saw in (
            (32.0, 32, "ok", "32 usable"),
            (4.0, 32, "ok", "4 usable (a CPU limit: 4 of the 32 this machine shows)"),
            (
                1.5,
                32,
                "warn",
                "1.5 usable (a CPU limit: 1.5 of the 32 this machine shows)",
            ),
            (2.0, 2, "warn", "2 usable"),
            (1.0, 1, "fail", "1 usable"),
        ):
            with (
                self.subTest(may=may),
                mock.patch.object(cgroup, "cpus_allowed", return_value=(may, shown)),
            ):
                row = hostcheck.cpus_check()
                self.assertEqual((row["status"], row["saw"]), (status, saw))


if __name__ == "__main__":
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    unittest.main()
