"""#2124 by the system bus: userns-setup.sh's private_usage. PID 1 reads cgroups as root and answers any account, so the
namespace service closing an account's cgroup files is not enough: systemd must keep no counters for user slices, user managers
and login sessions, and the bus must refuse process lists to every account but root. The function runs here into a temporary
folder; the files it writes are checked as systemd and dbus-daemon read them."""

import re
import socket
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

SETUP = Path(__file__).resolve().parents[2] / "kit/userns-setup.sh"
INSTALL = Path(__file__).resolve().parents[2] / "kit/install.sh"
TEARDOWN = Path(__file__).resolve().parents[3] / "valtools/labctl/personal_teardown.sh"
SYSTEMD1_POLICY = Path("/usr/share/dbus-1/system.d/org.freedesktop.systemd1.conf")
ACCOUNTING = (
    "CPUAccounting",
    "MemoryAccounting",
    "TasksAccounting",
    "IOAccounting",
    "IPAccounting",
)
PROCESS_LISTS = {("org.freedesktop.systemd1.Manager", "GetUnitProcesses")} | {
    (f"org.freedesktop.systemd1.{i}", "GetProcesses")
    for i in ("Service", "Slice", "Scope", "Socket", "Mount", "Swap")
}


def function_text() -> str:
    m = re.search(r"^private_usage\(\) \{.*?^\}$", SETUP.read_text(), re.S | re.M)
    if not m:
        raise AssertionError("userns-setup.sh has no private_usage function")
    return m.group(0)


def run_it(systemd: Path, dbus: Path) -> None:
    done = subprocess.run(
        [
            "bash",
            "-euo",
            "pipefail",
            "-c",
            function_text() + '\nprivate_usage "$1" "$2"\n',
            "-",
            str(systemd),
            str(dbus),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C",
        },  # a caller's BASH_ENV or shell functions decide nothing (SEC-2223 L5)
    )
    if done.returncode != 0:
        raise AssertionError(done.stderr)


def denied(policy: Path) -> set[tuple[str, str]]:
    """(interface, member) pairs the file denies to every account in the default context, each naming systemd as destination"""
    out: set[tuple[str, str]] = set()
    for pol in ET.parse(policy).getroot().findall("policy"):
        if pol.get("context") != "default":
            continue
        for rule in pol.findall("deny"):
            interface, member = rule.get("send_interface"), rule.get("send_member")
            if (
                rule.get("send_destination") == "org.freedesktop.systemd1"
                and interface
                and member
            ):
                out.add((interface, member))
    return out


class PrivateUsageTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.systemd, self.dbus = Path(tmp.name) / "systemd", Path(tmp.name) / "dbus"
        run_it(self.systemd, self.dbus)

    def test_systemd_keeps_no_counters_for_user_slices_managers_or_sessions(
        self,
    ) -> None:
        for unit, section in (
            ("user-.slice", "Slice"),
            ("user@.service", "Service"),
            ("session-.scope", "Scope"),
        ):
            f = self.systemd / f"{unit}.d/90-frostline-private-usage.conf"
            lines = [
                line
                for line in f.read_text().splitlines()
                if line and not line.startswith("#")
            ]
            self.assertEqual(lines[0], f"[{section}]", unit)
            self.assertEqual(lines[1:], [f"{k}=no" for k in ACCOUNTING], unit)
            self.assertEqual(f.stat().st_mode & 0o777, 0o644)
            # the installer's own run writes where systemd reads drop-ins, not somewhere a test chose
            self.assertIn("systemd=${1:-/etc/systemd/system}", function_text())
            self.assertIn("dbus=${2:-/etc/dbus-1/system.d}", function_text())

    def test_the_bus_refuses_every_process_list_to_accounts_but_root(self) -> None:
        policy = self.dbus / "frostline-private-usage.conf"
        self.assertEqual(denied(policy), PROCESS_LISTS)
        root = ET.parse(policy).getroot()
        self.assertEqual(
            [p.get("context") for p in root.findall("policy")], ["default"]
        )  # root's own policy still allows all
        self.assertEqual(root.findall(".//allow"), [])
        self.assertEqual(policy.stat().st_mode & 0o777, 0o644)

    def test_every_process_list_systemd_opens_to_all_is_closed(self) -> None:
        # a newer systemd that opens GetProcesses on another interface must fail here, not leak quietly
        if not SYSTEMD1_POLICY.exists():
            self.skipTest("no systemd bus policy on this host")
        opened = set()
        for pol in ET.parse(SYSTEMD1_POLICY).getroot().findall("policy"):
            if pol.get("context") == "default":
                for rule in pol.findall("allow"):
                    if rule.get("send_member") in ("GetProcesses", "GetUnitProcesses"):
                        opened.add(
                            (rule.get("send_interface"), rule.get("send_member"))
                        )
        self.assertTrue(opened)
        self.assertLessEqual(opened, denied(self.dbus / "frostline-private-usage.conf"))

    def test_a_second_run_writes_the_same(self) -> None:
        before = {
            p: p.read_bytes()
            for p in sorted(self.systemd.rglob("*.conf"))
            + [self.dbus / "frostline-private-usage.conf"]
        }
        run_it(self.systemd, self.dbus)
        after = {
            p: p.read_bytes()
            for p in sorted(self.systemd.rglob("*.conf"))
            + [self.dbus / "frostline-private-usage.conf"]
        }
        self.assertEqual(before, after)
        self.assertEqual(
            list(self.systemd.rglob("*.new")) + list(self.dbus.glob("*.new")), []
        )


class SetupRunsItTest(unittest.TestCase):
    def test_the_teardown_removes_every_file_it_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_it(Path(tmp) / "etc/systemd/system", Path(tmp) / "etc/dbus-1/system.d")
            written = sorted(
                "/" + str(p.relative_to(tmp)) for p in Path(tmp).rglob("*.conf")
            )
        self.assertEqual(len(written), 4)
        teardown = TEARDOWN.read_text()
        for f in written:
            self.assertIn(f, teardown)
        self.assertIn("org.freedesktop.DBus ReloadConfig", teardown)

    def test_setup_writes_it_before_the_daemon_reload_and_then_reloads_the_bus(
        self,
    ) -> None:
        lines = [line.strip() for line in SETUP.read_text().splitlines()]
        calls = [
            i
            for i, line in enumerate(lines)
            if re.match(r"private_usage\b", line) and "()" not in line
        ]
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertEqual(
            lines[call].split("#")[0].strip(), "private_usage"
        )  # not `|| true`: a failure stops the install
        reload = lines.index("systemctl daemon-reload")
        bus = [
            i
            for i, line in enumerate(lines)
            if line.startswith(
                "busctl call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus ReloadConfig"
            )
        ]
        self.assertEqual(len(bus), 1)  # a real command, not a comment or `: busctl ...`
        check = next(
            i for i, line in enumerate(lines) if line.startswith('if [ "$CHECK" = 1 ]')
        )
        self.assertLess(check, call)  # --check changes nothing
        self.assertLess(call, reload)
        self.assertLess(reload, bus[0])
        self.assertTrue(
            lines[bus[0]].endswith("|| {"), lines[bus[0]]
        )  # a bus that does not reload fails the install, loudly

    def test_writes_are_one_command_a_line(self) -> None:
        # errexit does not see a failure inside an && list: a lost drop-in must stop the install
        self.assertNotRegex(function_text(), r"\.new\S*\s*&&")
        self.assertNotRegex(function_text(), r"\|\|\s*true")

    def test_a_bus_that_does_not_reload_stops_the_install(self) -> None:
        text = SETUP.read_text()
        self.assertIn("\nset -euo pipefail\n", text)
        block = text[text.index("org.freedesktop.DBus ReloadConfig >/dev/null || {") :]
        self.assertRegex(block[: block.index("}")], r"\n\s*exit 1;?\s*$")


class UndoForAnOlderKit(unittest.TestCase):
    """SEC-2223 M1: `update --rollback` runs the newer installer with an older kit, whose userns-setup.sh neither writes nor removes
    the four files. The installer's share_usage_for_kit removes them for a kit without private_usage, and leaves them for one with it.
    """

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.systemd, self.dbus = self.root / "systemd", self.root / "dbus"
        run_it(self.systemd, self.dbus)
        self.written = sorted(
            p for p in self.root.rglob("*") if p.is_file()
        )  # what this head's install writes
        self.assertEqual(len(self.written), 4)
        self.log = self.root / "log"
        self.log.write_text("")
        m = re.search(
            r"^share_usage_for_kit\(\) \{.*?\n\}\n", INSTALL.read_text(), re.M | re.S
        )
        assert m, "install.sh has no share_usage_for_kit function"
        self.fn = m.group(0)

    def switch(
        self, private_usage: bool, bus: bool = True, reload_rc: int = 0
    ) -> subprocess.CompletedProcess:
        kit = self.root / "kit/install"
        kit.mkdir(parents=True, exist_ok=True)
        (kit / "userns-setup.sh").write_text(
            "private_usage() { # [SYSTEMD_DIR DBUS_DIR]\n}\n"
            if private_usage
            else "selftest() {\n}\n"
        )
        sock = self.root / "bus"
        if bus and not sock.exists():
            s = socket.socket(socket.AF_UNIX)
            self.addCleanup(s.close)
            s.bind(str(sock))
        stubs = (
            f'systemctl() {{ echo "systemctl $*" >> "$log"; return {reload_rc}; }}\n'
            'busctl() { echo "busctl $*" >> "$log"; }\n'
        )
        return subprocess.run(
            [
                "bash",
                "-uo",  # as install.sh runs it (set +e: doit handles exit codes itself)
                "pipefail",
                "-c",
                stubs + self.fn + 'log=$1; share_usage_for_kit "$2" "$3" "$4" "$5"',
                "-",
                str(self.log),
                str(self.root / "kit"),
                str(self.systemd),
                str(self.dbus),
                str(sock),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        )

    def test_a_kit_without_private_usage_leaves_none_of_its_files(self) -> None:
        done = self.switch(private_usage=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([p for p in self.written if p.exists()], [])
        self.assertEqual(
            self.log.read_text().splitlines(),
            [
                "systemctl daemon-reload",
                "busctl call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus ReloadConfig",
            ],
        )

    def test_a_kit_with_private_usage_keeps_them_and_reloads_nothing(self) -> None:
        done = self.switch(private_usage=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([p for p in self.written if not p.exists()], [])
        self.assertEqual(self.log.read_text(), "")

    def test_nothing_to_remove_reloads_nothing(self) -> None:
        for p in self.written:
            p.unlink()
        done = self.switch(private_usage=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.log.read_text(), "")

    def test_a_box_without_a_system_bus_still_reloads_systemd(self) -> None:
        done = self.switch(private_usage=False, bus=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.log.read_text().splitlines(), ["systemctl daemon-reload"])

    def test_a_failed_reload_fails_the_step(self) -> None:
        self.assertEqual(self.switch(private_usage=False, reload_rc=1).returncode, 1)

    def test_the_installer_runs_it_for_the_active_kit(self) -> None:
        self.assertIn(
            'doit "Resource usage the active kit expects" share_usage_for_kit "$(readlink -f -- "$PREFIX")"',
            INSTALL.read_text(),
        )

    def test_the_uninstall_lists_name_every_file(self) -> None:
        guide = (INSTALL.parents[3] / "INSTALL.md").read_text()
        m = re.search(
            r"^uninstall_account\(\) \{.*?^\}$", INSTALL.read_text(), re.M | re.S
        )
        assert m, "install.sh has no uninstall_account function"
        stays = m.group(0)  # its "these stay" line
        for p in self.written:
            if p.is_relative_to(self.dbus):
                real = "/etc/dbus-1/system.d/" + p.name
                self.assertIn(real, stays)
            else:
                real = "/etc/systemd/system/" + str(p.relative_to(self.systemd))
                self.assertIn(p.parent.name.removesuffix(".d"), stays)
                self.assertIn("}.d/" + p.name, stays)
            self.assertIn(real, guide)


if __name__ == "__main__":
    unittest.main()
