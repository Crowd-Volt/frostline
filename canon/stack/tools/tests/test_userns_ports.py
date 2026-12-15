"""userns-setup.sh leaves privileged ports root's: it never lets accounts bind below 1024, and it takes back an older kit's box-wide
net.ipv4.ip_unprivileged_port_start=80. Runs unprivileged: the drop-in path is a temp file and sysctl is a stub."""

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

SETUP = Path(__file__).resolve().parents[2] / "kit/userns-setup.sh"


def ports_fn() -> str:
    m = re.search(r"^close_low_ports\(\) \{.*?^\}$", SETUP.read_text(), re.S | re.M)
    if not m:
        raise AssertionError("userns-setup.sh has no close_low_ports function")
    return m.group(0)


class LowPorts(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.conf = self.t / "62-frostline-ports.conf"
        self.calls = self.t / "calls"
        self.bin = self.t / "bin"
        self.bin.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_fn(self, value: int) -> list[str]:
        stub = self.bin / "sysctl"
        stub.write_text(
            f'#!/bin/sh\necho "$*" >> "{self.calls}"\n[ "$1" = -n ] && echo {value}\nexit 0\n'
        )
        stub.chmod(0o755)
        script = (
            f"say() {{ :; }}\nPORTS_CONF={self.conf}\n{ports_fn()}\nclose_low_ports\n"
        )
        r = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            env={"PATH": f"{self.bin}:/usr/bin:/bin"},
            timeout=30,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_a_fresh_box_keeps_the_kernel_value(self) -> None:
        self.assertEqual(self.run_fn(1024), [])
        self.assertFalse(self.conf.exists())

    def test_an_older_kits_setting_is_taken_back(self) -> None:
        self.conf.write_text("net.ipv4.ip_unprivileged_port_start = 80\n")
        calls = self.run_fn(80)
        self.assertFalse(self.conf.exists())
        self.assertIn("-q -w net.ipv4.ip_unprivileged_port_start=1024", calls)

    def test_an_administrators_own_value_stays(self) -> None:
        self.conf.write_text("net.ipv4.ip_unprivileged_port_start = 80\n")
        calls = self.run_fn(0)
        self.assertFalse(self.conf.exists())
        self.assertFalse([c for c in calls if " -w " in f" {c} "])

    def test_the_setup_runs_it(self) -> None:
        # the function is called by the script itself, at the top level, after it is defined
        text = SETUP.read_text()
        self.assertRegex(text, r"(?m)^close_low_ports$")
        self.assertLess(
            text.index("close_low_ports() {"), text.index("\nclose_low_ports\n")
        )

    def test_nothing_in_the_script_lowers_it(self) -> None:
        text = SETUP.read_text()
        self.assertNotRegex(
            text,
            r"ip_unprivileged_port_start\s*=\s*([0-9]|[1-9][0-9]|[1-9][0-9]{2}|10[01][0-9]|102[0-3])\b",
        )


if __name__ == "__main__":
    unittest.main()
