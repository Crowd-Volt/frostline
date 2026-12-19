"""item 7 (MEASURED 2026-12-19 on Debian 13's 6.12.122+deb13-cloud-arm64): a kernel without CONFIG_ANON_VMA_NAME cannot name
mldr's VM_PROT_NONE reservations, the guard fails closed and every app aborts at start. install.sh and `frostline doctor` ask
the running kernel with the same probe and refuse, naming the option and the kernels known to have it."""

import os
import platform
import re
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import frostline_hostcheck as HC  # noqa: E402

INSTALL = HERE.parent / "kit" / "install.sh"
DEBIAN = "6.12.122+deb13-cloud-arm64"


def run_row(out: str, rc: int, kv: str = DEBIAN) -> str:
    """install.sh's `vma name row`, run in bash with a stand-in python3 that prints OUT and exits RC; ok/bad/warn print
    STATUS|ROW|TEXT"""
    text = INSTALL.read_text()
    block = text[
        text.index("# >>> vma name row\n") : text.index("# <<< vma name row\n")
    ]
    with tempfile.TemporaryDirectory() as tmp:
        fake = Path(tmp) / "python3"
        fake.write_text('#!/bin/sh\nprintf "%s\\n" "$FAKE_OUT"; exit "$FAKE_RC"\n')
        fake.chmod(0o755)
        script = (
            'ok() { printf "ok|%s|%s" "$1" "$2"; }; bad() { printf "bad|%s|%s" "$1" "$2"; }; '
            'warn() { printf "warn|%s|%s" "$1" "$2"; }\n' + block
        )
        return subprocess.run(
            ["/bin/bash", "-c", script],
            env={
                "PATH": f"{tmp}:/usr/bin:/bin",
                "FAKE_OUT": out,
                "FAKE_RC": str(rc),
                "kv": kv,
            },
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout


class VmaNameCheck(unittest.TestCase):
    def test_doctor_refuses_a_kernel_that_cannot_name_memory(self) -> None:
        got = HC.vma_name_check(DEBIAN, probe=lambda: "missing:Invalid argument")
        self.assertEqual(got["status"], "fail")
        self.assertIn(
            f"{DEBIAN} cannot name anonymous memory (prctl PR_SET_VMA_ANON_NAME: Invalid argument)",
            got["saw"],
        )
        self.assertIn("CONFIG_ANON_VMA_NAME", got["saw"])
        for named in (
            "CONFIG_ANON_VMA_NAME=y",
            "Ubuntu 24.04 and 26.04",
            "no Debian 13 kernel does",
        ):
            self.assertIn(named, got["fix"])

    def test_doctor_passes_a_kernel_that_names_memory(self) -> None:
        got = HC.vma_name_check("7.0.0-1021-aws", probe=lambda: "ok")
        self.assertEqual(
            got,
            {
                "status": "ok",
                "saw": "names anonymous memory (7.0.0-1021-aws)",
                "fix": None,
            },
        )

    def test_doctor_refuses_when_the_probe_cannot_answer(self) -> None:
        def broken() -> str:
            raise subprocess.TimeoutExpired("python3", 30)

        for probe, shown in (
            (lambda: "error:Operation not permitted", "Operation not permitted"),
            (lambda: "error:name not in maps", "name not in maps"),
            (lambda: "", ""),
            (lambda: "ok\x1b[2J", "ok[2J"),
            (broken, "timed out"),
        ):
            with self.subTest(shown=shown):
                got = HC.vma_name_check("7.0.0", probe=probe)
                self.assertEqual(got["status"], "fail", got)
                self.assertIn("could not ask 7.0.0", got["saw"])
                self.assertIn(shown, got["saw"])
                self.assertNotRegex(got["saw"], r"[\x00-\x1f\x7f]")
                self.assertTrue(got["fix"].endswith(HC.VMA_NAME_FIX))

    def test_installer_row_gives_doctors_verdict(self) -> None:
        # anything but "ok" refuses, a python that cannot ask included (as the Landlock row, SEC-3442 F1)
        for out, rc, want, shown in (
            ("ok", 0, "ok", "names anonymous memory"),
            (
                "missing:Invalid argument",
                0,
                "bad",
                f"{DEBIAN} cannot name anonymous memory",
            ),
            ("error:name not in maps", 0, "bad", "could not ask"),
            ("", 0, "bad", "could not ask"),
            (
                "error:mmap Cannot allocate memory",
                1,
                "bad",
                "mmap Cannot allocate memory",
            ),
            (
                "ModuleNotFoundError: No module named '_ctypes'",
                1,
                "bad",
                "No module named '_ctypes'",
            ),
            ("\x1b[31mok", 0, "bad", "could not ask"),
        ):
            with self.subTest(out=out, rc=rc):
                row = run_row(out, rc)
                self.assertTrue(row.startswith(want + "|kernel VMA names|"), row)
                self.assertIn(shown, row)
                self.assertNotIn("\x1b", row)
                if want == "bad":
                    self.assertIn("CONFIG_ANON_VMA_NAME", row)
                    self.assertTrue(row.endswith(HC.VMA_NAME_FIX), row)

    def test_installer_runs_doctors_probe(self) -> None:
        text = INSTALL.read_text()
        self.assertEqual(text.count(f"python3 -I -c '{HC.VMA_NAME_PROBE}'"), 1)
        self.assertIn(
            'int.from_bytes(b"SVMA","big")', HC.VMA_NAME_PROBE
        )  # PR_SET_VMA ("SVMA"), then PR_SET_VMA_ANON_NAME (0)
        self.assertIn("[anon:frostline-probe]", HC.VMA_NAME_PROBE)

    def test_doctor_lists_the_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "state").mkdir()
            cfg = types.SimpleNamespace(
                state=f"{tmp}/state",
                cache=f"{tmp}/state",
                stack=str(HERE.parent),
                installed=False,
            )
            real = HC.vma_name_check
            for probe, want in (
                (lambda: "missing:Invalid argument", "fail"),
                (lambda: "ok", "ok"),
            ):
                with (
                    self.subTest(want=want),
                    mock.patch.object(
                        HC, "vma_name_check", lambda k, p=probe: real(k, probe=p)
                    ),
                ):
                    result = HC.run(cfg)
                    row = next(
                        c for c in result["checks"] if c["name"] == "kernel VMA names"
                    )
                    self.assertEqual(row["status"], want, row)
                    if want == "fail":
                        self.assertFalse(result["ok"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux procfs")
    def test_this_kernel(self) -> None:
        # the real probe, against this kernel's own build config when the box has one
        config = Path("/boot") / f"config-{platform.release()}"
        try:
            text = config.read_text()
        except OSError:
            self.skipTest(f"no {config}")
        if "CONFIG_ANON_VMA_NAME=y" in text:
            want = "ok"
        elif re.search(r"^# CONFIG_ANON_VMA_NAME is not set$", text, re.M):
            want = "fail"
        else:
            self.skipTest("the option is not in this config")
        got = HC.vma_name_check()
        self.assertEqual(got["status"], want, got)
        p = subprocess.run(
            [sys.executable, "-I", "-c", HC.VMA_NAME_PROBE],
            capture_output=True,
            text=True,
            timeout=30,
            env={"PATH": os.defpath},
        )
        self.assertEqual(
            p.stdout.strip(), "ok" if want == "ok" else "missing:Invalid argument"
        )


if __name__ == "__main__":
    unittest.main()
