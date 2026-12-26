"""lab 5 r33 + the #1183 review fixes: frostline_ksm.py against a fake sysfs directory, a fake systemctl and temporary trees (no
root, no kernel change, nothing on the host is touched). Every directory these tests make is chmod'ed 0755 on purpose: the
labs run under umask 002 and the helper refuses group-writable paths."""

import ast
import importlib.util
import json
import os
import re
import signal
import subprocess
import tempfile
import unittest
from collections.abc import Iterable
from pathlib import Path
from types import ModuleType
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
STACK = TOOLS.parent
ME = os.getuid()


def load(d: str | Path) -> ModuleType:
    """the module, pointed at a fake sysfs / unit / opt-in / prior / proc under d; root's trust moved to this user and to d"""
    spec = importlib.util.spec_from_file_location(
        "frostline_ksm_under_test", TOOLS / "frostline_ksm.py"
    )
    assert spec is not None and spec.loader is not None
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    d = Path(d)
    for sub in ("etc", "proc"):
        (d / sub).mkdir(exist_ok=True)
        os.chmod(d / sub, 0o755)
    os.chmod(d, 0o755)
    meminfo = d / "meminfo"
    meminfo.write_text("MemAvailable:   33554432 kB\n")  # 32 GiB
    m.__dict__.update(
        ROOT=d / "ksm",
        UNIT=d / "etc" / "frostline-ksm.service",
        TEAM_OPTIN=d / "etc" / "ksm-team",
        PRIOR=d / "etc" / "ksm-prior.json",
        PROC=d / "proc",
        MEMINFO=meminfo,
        TRUST_UID=ME,
        TRUST_STOP=d.parent,
    )
    return m


def fake(
    d: str | Path, advisor: bool = True, run: str = "0", **extra: int | str
) -> Path:
    root = Path(d) / "ksm"
    root.mkdir()
    vals = {
        "run": run,
        "use_zero_pages": "0",
        "pages_sharing": "0",
        "pages_shared": "0",
        "ksm_zero_pages": "0",
        "pages_to_scan": "100",
        "sleep_millisecs": "20",
    }
    vals.update(extra)
    for k, v in vals.items():
        (root / k).write_text(str(v) + "\n")
    if advisor:
        (root / "advisor_mode").write_text("[none] scan-time\n")
        (root / "advisor_max_cpu").write_text("70\n")
    return root


def installed_copy(d: str | Path) -> Path:
    """a copy of the helper in a directory this user owns and nobody else can write: stands for the kit's root-owned copy"""
    inst = Path(d) / "kit" / "stack" / "tools"
    inst.mkdir(parents=True)
    for p in (inst, inst.parent, inst.parent.parent):
        os.chmod(p, 0o755)
    f = inst / "frostline_ksm.py"
    f.write_text((TOOLS / "frostline_ksm.py").read_text())
    os.chmod(f, 0o644)
    return f


def cp(rc: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["systemctl"], rc, out, err)


class Sysctl:
    """a fake systemctl: records (args, did-the-unit-file-exist) and answers from a table"""

    def __init__(
        self, m: ModuleType, fail: Iterable[str] = (), enabled: str = "enabled"
    ) -> None:
        self.m, self.fail, self.enabled, self.calls = m, set(fail), enabled, []

    def __call__(
        self, cmd: list[str], **kw: object
    ) -> subprocess.CompletedProcess[str]:
        assert cmd[0] == "systemctl", cmd
        self.calls.append((tuple(cmd[1:]), self.m.UNIT.exists()))
        if cmd[1] in self.fail:
            return cp(1, "", f"Failed to {cmd[1]}: access denied")
        if cmd[1] == "is-enabled":
            return cp(0 if self.enabled == "enabled" else 1, self.enabled + "\n")
        return cp(0)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)


class Settings(Base):
    def test_enable_sets_the_measured_settings(self) -> None:
        root = fake(self.d)
        m = load(self.d)
        st = m.enable(25)
        self.assertEqual((root / "run").read_text().strip(), "1")
        self.assertEqual((root / "use_zero_pages").read_text().strip(), "1")
        self.assertEqual((root / "advisor_mode").read_text().strip(), "scan-time")
        self.assertEqual((root / "advisor_max_cpu").read_text().strip(), "25")
        self.assertEqual(st["run"], 1)
        self.assertTrue(st["max_cpu_applied"])

    def test_no_advisor_kernel_surfaces_that_the_cpu_cap_is_not_applied(self) -> None:
        root = fake(self.d, advisor=False)
        st = load(self.d).enable(25)
        self.assertEqual((root / "run").read_text().strip(), "1")
        self.assertIs(st["max_cpu_applied"], False)
        self.assertIn("25 %", " ".join(st["warnings"]))
        self.assertIn("fixed scan rate", " ".join(st["warnings"]))

    def test_a_denied_cpu_cap_write_puts_every_setting_back(self) -> None:
        root = fake(self.d)
        (root / "use_zero_pages").write_text("0\n")
        m = load(self.d)
        real = m._write

        def deny(name: str, value: int | str) -> None:
            if name == "advisor_max_cpu":
                raise PermissionError(13, "Permission denied")
            real(name, value)

        with mock.patch.object(m, "_write", deny):
            with self.assertRaises(RuntimeError) as cm:
                m.enable(25)
        self.assertIn("restored", str(cm.exception))
        self.assertEqual(
            (root / "use_zero_pages").read_text().strip(), "0"
        )  # was left at 1 before the fix
        self.assertEqual(
            (root / "advisor_mode").read_text().strip(), "none"
        )  # was left at scan-time
        self.assertEqual((root / "run").read_text().strip(), "0")

    def test_main_exits_1_when_the_settings_cannot_be_written(self) -> None:
        fake(self.d)
        m = load(self.d)
        with (
            mock.patch.object(
                m, "_write", side_effect=PermissionError(13, "Permission denied")
            ),
            mock.patch("builtins.print") as pr,
        ):
            self.assertEqual(m.main(["enable"]), 1)
        self.assertIs(json.loads(pr.call_args[0][0])["ok"], False)

    def test_pre_existing_scanner_settings_are_recorded_once_and_restored_by_disable(
        self,
    ) -> None:
        root = fake(self.d)
        (root / "use_zero_pages").write_text("1\n")  # an admin's own settings
        (root / "advisor_max_cpu").write_text("55\n")
        m = load(self.d)
        m.enable(30)
        m.enable(
            20
        )  # repeated enable: converges, and must not record OUR values as 'prior'
        self.assertEqual((root / "advisor_max_cpu").read_text().strip(), "20")
        st = m.disable()
        self.assertEqual((root / "advisor_max_cpu").read_text().strip(), "55")
        self.assertEqual((root / "use_zero_pages").read_text().strip(), "1")
        self.assertEqual((root / "advisor_mode").read_text().strip(), "none")
        self.assertFalse(m.PRIOR.exists())
        self.assertEqual(st["run"], 0)

    def test_a_prior_record_from_another_boot_is_ignored(self) -> None:
        root = fake(self.d)
        m = load(self.d)
        m.PRIOR.write_text(
            json.dumps(
                {"boot_id": "some-older-boot", "settings": {"advisor_max_cpu": 99}}
            )
        )
        m.enable(30)
        self.assertEqual(
            json.loads(m.PRIOR.read_text())["settings"]["advisor_max_cpu"], 70
        )  # re-recorded for this boot
        m.disable()
        self.assertEqual((root / "advisor_max_cpu").read_text().strip(), "70")


class Stop(Base):
    def test_routine_disable_stops_scanning_and_never_unmerges(self) -> None:
        root = fake(self.d, pages_sharing=5000, pages_shared=100)
        m = load(self.d)
        m.enable()
        m.disable()
        self.assertEqual(
            (root / "run").read_text().strip(), "0"
        )  # run=2 is the host-wide unmerge; the fix made it explicit

    def test_the_boot_units_stop_command_is_the_routine_one(self) -> None:
        f = installed_copy(self.d)
        t = load(self.d).unit_text(30, f)
        stop = [ln for ln in t.splitlines() if ln.startswith("ExecStop=")][0]
        self.assertTrue(stop.endswith(" disable"), stop)
        self.assertNotIn("--unmerge", t)

    def test_unmerge_is_explicit_and_checks_headroom(self) -> None:
        root = fake(
            self.d, pages_sharing=2_000_000, pages_shared=1000, ksm_zero_pages=0
        )  # ~7.6 GiB saved
        m = load(self.d)
        m.MEMINFO.write_text("MemAvailable:    2097152 kB\n")  # 2 GiB free
        with self.assertRaises(RuntimeError) as cm:
            m.disable(unmerge=True)
        self.assertIn("refusing to unmerge", str(cm.exception))
        self.assertEqual((root / "run").read_text().strip(), "0")  # nothing written
        st = m.disable(unmerge=True, force=True)
        self.assertEqual((root / "run").read_text().strip(), "2")
        self.assertIs(
            st["unmerge_complete"], False
        )  # pages still shared: the fake kernel did not unmerge

    def test_unmerge_reports_complete_when_nothing_is_left(self) -> None:
        root = fake(self.d)
        st = load(self.d).disable(unmerge=True)
        self.assertEqual((root / "run").read_text().strip(), "2")
        self.assertIs(st["unmerge_complete"], True)

    def test_a_failed_unmerge_write_is_an_error_with_the_pages_still_saved(
        self,
    ) -> None:
        fake(self.d, pages_sharing=300, pages_shared=100)
        m = load(self.d)
        real = m._write

        def deny(name: str, value: int | str) -> None:
            if name == "run":
                raise OSError(12, "Cannot allocate memory")
            real(name, value)

        with mock.patch.object(m, "_write", deny):
            with self.assertRaises(RuntimeError) as cm:
                m.disable(unmerge=True)
        self.assertIn("200 page", str(cm.exception))

    def test_main_disable_unmerge_flags(self) -> None:
        root = fake(self.d)
        m = load(self.d)
        with mock.patch("builtins.print"):
            self.assertEqual(m.main(["disable"]), 0)
            self.assertEqual((root / "run").read_text().strip(), "0")
            self.assertEqual(m.main(["disable", "--unmerge"]), 0)
            self.assertEqual((root / "run").read_text().strip(), "2")
            self.assertEqual(m.main(["disable", "--bogus"]), 2)


class Persist(Base):
    def setUp(self) -> None:
        super().setUp()
        fake(self.d)
        self.m = load(self.d)
        self.script = installed_copy(self.d)
        self.m.__file__ = str(self.script)  # the helper 'runs from' the installed copy

    def test_unit_points_at_the_installed_copy(self) -> None:
        t = self.m.unit_text(30)
        self.assertIn(
            f"ExecStart=/usr/bin/python3 -I -B {self.script} enable --max-cpu 30", t
        )

    def test_checkout_copy_is_refused(self) -> None:
        m = load(self.d)
        m.__dict__["TRUST_UID"] = (
            0  # root's real rule: the file and its parents must be root's (this temporary tree is the user's)
        )
        m.__file__ = str(self.script)
        with self.assertRaises(RuntimeError) as cm:
            m.unit_text(30)
        self.assertIn("root-owned copy installed with the kit", str(cm.exception))

    def test_group_writable_parent_or_file_is_refused(self) -> None:
        os.chmod(self.script.parent.parent, 0o775)
        with self.assertRaises(RuntimeError) as cm:
            self.m.unit_text(30)
        self.assertIn("writable by group or others", str(cm.exception))
        os.chmod(self.script.parent.parent, 0o755)
        os.chmod(self.script, 0o666)
        with self.assertRaises(RuntimeError):
            self.m.unit_text(30)

    def test_a_link_in_the_path_is_refused(self) -> None:
        ok, why = self.m.trusted_chain(self.d / "link")
        self.assertFalse(ok)
        link = self.d / "link"
        link.symlink_to(self.script)
        ok, why = self.m.trusted_chain(link)
        self.assertFalse(ok)
        self.assertIn("symbolic link", why)

    def test_main_persist_from_an_untrusted_copy_changes_nothing(self) -> None:
        m = load(self.d)
        m.__dict__["TRUST_UID"] = 0
        m.__file__ = str(self.script)
        root = self.d / "ksm"
        with (
            mock.patch("builtins.print") as pr,
            mock.patch.object(m.subprocess, "run", Sysctl(m)),
        ):
            self.assertEqual(m.main(["enable", "--persist"]), 1)
        self.assertIs(json.loads(pr.call_args[0][0])["ok"], False)
        self.assertEqual(
            (root / "run").read_text().strip(), "0"
        )  # refused BEFORE the scanner was touched
        self.assertFalse(m.UNIT.exists())

    def test_a_failing_systemctl_is_not_reported_as_persisted(self) -> None:
        for failing in ("enable", "daemon-reload"):
            with self.subTest(failing=failing):
                sc = Sysctl(self.m, fail=(failing,))
                with (
                    mock.patch("builtins.print") as pr,
                    mock.patch.object(self.m.subprocess, "run", sc),
                ):
                    rc = self.m.main(["enable", "--persist"])
                out = json.loads(pr.call_args[0][0])
                self.assertEqual(rc, 1)  # was exit 0 with ok=true, persist=true
                self.assertIs(out["ok"], False)
                self.assertIs(out["persist"], False)
                self.assertIn("not persisted", out["error"])
                self.assertFalse(
                    self.m.UNIT.exists()
                )  # no unit that looks installed but is not enabled

    def test_a_systemctl_timeout_is_an_error(self) -> None:
        def hang(cmd: list[str], **kw: object) -> None:
            raise subprocess.TimeoutExpired(cmd, 60)

        with mock.patch.object(self.m.subprocess, "run", hang):
            with self.assertRaises(RuntimeError) as cm:
                self.m.persist(True, 30)
        self.assertIn("timed out", str(cm.exception))

    def test_status_asks_systemd_not_the_file(self) -> None:
        self.m.UNIT.write_text("x")
        with mock.patch.object(
            self.m.subprocess, "run", Sysctl(self.m, enabled="disabled")
        ):
            st = self.m.status()
        self.assertTrue(st["unit_present"])
        self.assertIs(
            st["persist"], False
        )  # a unit file that systemd did not enable is not boot persistence
        with mock.patch.object(
            self.m.subprocess, "run", Sysctl(self.m, enabled="enabled")
        ):
            self.assertIs(self.m.status()["persist"], True)

    def test_removal_reloads_systemd_after_the_unit_is_gone(self) -> None:
        sc = Sysctl(self.m)
        with mock.patch.object(self.m.subprocess, "run", sc):
            self.m.persist(True, 30)
            sc.calls.clear()
            self.m.persist(False, 30)
        self.assertEqual(
            [c[0] for c in sc.calls],
            [("disable", self.m.UNIT.name), ("daemon-reload",)],
        )
        self.assertEqual(
            sc.calls[-1][1], False
        )  # the file was already unlinked when daemon-reload ran
        self.assertFalse(self.m.UNIT.exists())

    def test_removal_failure_keeps_the_unit_and_says_so(self) -> None:
        sc = Sysctl(self.m)
        with mock.patch.object(self.m.subprocess, "run", sc):
            self.m.persist(True, 30)
        with mock.patch.object(
            self.m.subprocess, "run", Sysctl(self.m, fail=("disable",))
        ):
            with mock.patch("builtins.print") as pr:
                self.assertEqual(self.m.main(["disable", "--no-persist"]), 1)
        self.assertIs(json.loads(pr.call_args[0][0])["ok"], False)
        self.assertTrue(self.m.UNIT.exists())


class TeamOptIn(Base):
    def setUp(self) -> None:
        super().setUp()
        fake(self.d)
        self.m = load(self.d)

    def test_no_file_no_opt_in(self) -> None:
        ok, why = self.m.team_optin()
        self.assertFalse(ok)

    def test_team_allow_needs_the_flag_and_root(self) -> None:
        with self.assertRaises(RuntimeError):
            self.m.team_allow(False)
        with mock.patch.object(self.m, "_is_root", return_value=False):
            with self.assertRaises(RuntimeError) as cm:
                self.m.team_allow(True)
        self.assertIn("as root", str(cm.exception))
        self.assertFalse(self.m.TEAM_OPTIN.exists())

    def test_team_allow_writes_a_protected_file_and_deny_removes_it(self) -> None:
        with (
            mock.patch.object(self.m, "_is_root", return_value=True),
            mock.patch("builtins.print"),
        ):
            self.assertEqual(
                self.m.main(["team-allow"]), 1
            )  # without the acknowledgment
            self.assertEqual(self.m.main(["team-allow", "--accept-side-channel"]), 0)
            self.assertTrue(self.m.team_optin()[0])
            self.assertEqual(os.stat(self.m.TEAM_OPTIN).st_mode & 0o777, 0o644)
            self.assertEqual(self.m.main(["team-deny"]), 0)
        self.assertFalse(self.m.team_optin()[0])

    def test_a_file_a_member_could_have_written_does_not_count(self) -> None:
        self.m.TEAM_OPTIN.write_text("{}")
        os.chmod(self.m.TEAM_OPTIN, 0o666)
        self.assertFalse(self.m.team_optin()[0])  # world-writable file
        os.chmod(self.m.TEAM_OPTIN, 0o644)
        self.assertTrue(self.m.team_optin()[0])
        os.chmod(self.m.TEAM_OPTIN.parent, 0o775)
        self.assertFalse(self.m.team_optin()[0])  # group-writable directory above it
        os.chmod(self.m.TEAM_OPTIN.parent, 0o755)
        self.m.__dict__["TRUST_UID"] = ME + 1
        self.assertFalse(self.m.team_optin()[0])  # owned by someone who is not root

    def test_team_deny_reports_devices_still_marked(self) -> None:
        for pid, mark in (("101", "yes"), ("102", "no"), ("103", "yes")):
            (self.m.PROC / pid).mkdir()
            (self.m.PROC / pid / "ksm_stat").write_text(
                f"ksm_rmap_items 0\nksm_merge_any: {mark}\n"
            )
        (self.m.PROC / "self").mkdir()
        self.assertEqual(self.m.marked_processes(), 2)
        with (
            mock.patch.object(self.m, "_is_root", return_value=True),
            mock.patch("builtins.print") as pr,
        ):
            self.assertEqual(self.m.main(["team-deny"]), 0)
        out = json.loads(pr.call_args[0][0])
        self.assertEqual(out["marked_processes"], 2)
        self.assertIn("recycle", out["note"])


class Kit(unittest.TestCase):
    def test_the_kit_ships_the_host_helper(self) -> None:
        tree = ast.parse((STACK / "kit" / "make_kit412.py").read_text())
        tools = None
        for n in tree.body:
            if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "TOOLS":
                tools = ast.literal_eval(n.value)
        assert isinstance(tools, list)
        self.assertIn(
            "frostline_ksm.py", tools
        )  # was missing: the helper was not in the installed kit
        self.assertTrue((STACK / "tools" / "frostline_ksm.py").is_file())

    def test_the_runner_that_imports_it_is_in_the_same_kit(self) -> None:
        launch = (STACK / "runner" / "launch.py").read_text()
        self.assertIn("import frostline_ksm", launch)


class InstallerSingleOwner(unittest.TestCase):
    """lab 5 r34 (root's ruling): install.sh's page-merging policy (etc_put, ksm_on, ksm_off, ksm_policy), extracted from
    kit/install.sh and run under bash as the installer runs them: `set +e` (install.sh's errexit is off from its main body on)
    and a doit that ends the install on a step's failure; chown and frostline_ksm.py are stubs, /etc/frostline and the
    kernel's /sys/kernel/mm/ksm are scratch folders, SINGLE_OWNER as the argument parser leaves it."""

    INSTALL = TOOLS.parent / "kit" / "install.sh"

    def function(self, name: str) -> str:
        s = self.INSTALL.read_text()
        m = re.search(rf"\n{name}\(\) *\{{", s)
        assert m, name
        i = m.start() + 1
        eol = s.index("\n", i) + 1
        j = eol if s[i:eol].rstrip().endswith("}") else s.index("\n}\n", i) + 3
        return s[i:j]

    def run_block(
        self,
        single: int | str,
        now: str | None = None,
        *,
        ksm: str = "on",
        enable_rc: int = 0,
        disable_rc: int = 0,
        link: bool = False,
        link_text: str = "keep\n",
        special: str = "",
        timeout: int = 30,
        others: str = "true",
        team: bool = False,
    ) -> str:
        import subprocess

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            etc, sysfs, tools, bin_ = (
                root / "etc",
                root / "ksm-sysfs",
                root / "kit/stack/tools",
                root / "bin",
            )
            for x in (etc, tools, bin_):
                x.mkdir(parents=True)
            if (
                ksm != "absent"
            ):  # "on": the kernel's run file writable; "ro": present, not writable (a container)
                sysfs.mkdir()
                (sysfs / "run").write_text("0\n")
                (sysfs / "run").chmod(0o644 if ksm == "on" else 0o444)
            if (
                special == "fifo"
            ):  # SEC-3499-delta D3: a read that opened it would wait for a writer
                os.mkfifo(etc / "ksm")
            elif (
                special == "huge"
            ):  # a sparse 16 GiB file: only a bounded read of it ends at once
                with open(etc / "ksm", "wb") as f:
                    f.truncate(16 << 30)
            elif link:
                (root / "elsewhere").write_text(link_text)
                (etc / "ksm").symlink_to(root / "elsewhere")
            elif now is not None:
                (etc / "ksm").write_text(now + "\n")
            (tools / "frostline_ksm.py").write_text(
                "import sys\nprint('KSM', *sys.argv[1:])\n"
                + f"sys.exit({{'enable': {enable_rc}, 'disable': {disable_rc}}}[sys.argv[1]])\n"
            )
            if team:
                (root / "team.json").write_text("{}")
            (bin_ / "chown").write_text("#!/bin/sh\nexit 0\n")
            (bin_ / "chown").chmod(0o755)
            script = (
                'set +e\ndoit() { echo "DOIT $1"; shift; "$@" || exit 1; }\nwarn() { echo "WARN $1: $2"; }\n'
                + f"SINGLE_OWNER={single}; PREFIX={root / 'kit'}; ACCOUNT_UID=1002; TEAM_JSON={root / 'team.json'}\n"
                + f"set -o pipefail; others_here() {{ {others}; }}\n"
                + "".join(
                    self.function(n)
                    for n in ("etc_put", "ksm_on", "ksm_off", "ksm_policy")
                )
                + f'ksm_policy {etc} {sysfs}\necho "install goes on"\n'
            )
            cmd = ["bash", "-c", script]
            if ksm == "ro" and os.geteuid() == 0:
                # SEC-3499-delta D2: root writes a 0444 file, so a root run makes the folder a read-only bind in its own
                # mount namespace, as a container's sysfs is
                cmd = [
                    "unshare",
                    "-m",
                    "sh",
                    "-c",
                    'mount --bind "$1" "$1" && mount -o remount,bind,ro "$1" && exec bash -c "$2"',
                    "sh",
                    str(sysfs),
                    script,
                ]
            # its own process group, killed whole on a timeout: a read that regressed and blocks on the FIFO leaves no
            # reader behind
            run = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env={"PATH": f"{bin_}:/usr/bin:/bin:/usr/sbin:/sbin"},
                start_new_session=True,
            )
            try:
                stdout, _ = run.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(run.pid, signal.SIGKILL)
                run.communicate()
                raise
            out = subprocess.CompletedProcess(cmd, run.returncode, stdout)
            f = etc / "ksm"
            state = (
                "link"
                if f.is_symlink()
                else special
                if special
                else (f.read_text().strip() if f.exists() else "none")
            )
            mode = (
                oct(f.lstat().st_mode & 0o777)
                if f.exists() and not f.is_symlink()
                else ""
            )
            left = sorted(p.name for p in etc.iterdir())
            kept = (root / "elsewhere").read_text() if link else ""
            return f"rc={out.returncode}\n{out.stdout}file={state} {mode}\nleft={left}\nkept={kept!r}\n"

    def test_single_owner_enables_then_writes_roots_file(self) -> None:
        out = self.run_block(1)
        self.assertIn("DOIT Page merging for devices (single-owner box)", out)
        self.assertIn("KSM enable --persist", out)
        self.assertIn("file=single-owner 0o644", out)
        self.assertIn("left=['ksm']", out)  # etc_put: no .partial left (SEC-3482 FU-1)

    def test_a_second_persons_frostline_turns_page_merging_off(self) -> None:
        """root's ruling for #314: merging is for a machine one person owns; the timing of a merged page is a side channel"""
        two = r"printf 'ana\t1001\t/s\nDOM cy\t1003\t/s\n'"
        for others, who in ((two, "ana, DOM cy"), ("false", "who could not be read")):
            for single, now, file in (
                ('""', "single-owner", "shared"),
                (1, "single-owner", "shared"),
                (1, None, "none"),
            ):
                with self.subTest(others=others, single=single, now=now):
                    out = self.run_block(single, now, others=others)
                    self.assertIn("WARN page merging: off here: somebody else", out)
                    self.assertIn(f"({who})", out)
                    self.assertNotIn("KSM enable", out)
                    self.assertEqual("KSM disable" in out, now is not None)
                    self.assertIn(f"file={file} ", out)
                    self.assertIn("install goes on", out)
            for single, now in (('""', None), ('""', "shared"), (0, "shared")):
                with self.subTest(others=others, single=single, now=now):
                    self.assertNotIn("WARN", self.run_block(single, now, others=others))
        with self.subTest("a team has a rule of its own (team-allow)"):
            out = self.run_block('""', "single-owner", others=two, team=True)
            self.assertNotIn("WARN", out)
            self.assertIn("file=single-owner", out)

    def test_a_failed_enable_leaves_no_single_owner_file(self) -> None:
        # SEC-3482 FU-3: the file only once merging is on; a real failure still stops, as doit does (SEC-3499 F2: under
        # the installer's set +e, so the `&&` in ksm_on is what keeps the file unwritten)
        for now in (None, "shared"):
            with self.subTest(now=now):
                out = self.run_block(1, now, enable_rc=1)
                self.assertIn("rc=1", out)
                self.assertIn(f"file={now or 'none'} ", out)
                self.assertNotIn("install goes on", out)

    def test_a_kernel_without_ksm_warns_and_the_install_goes_on(self) -> None:
        # SEC-3482 FU-3: before, enable raised after hold_core and the install stopped with the core switch lock held; the
        # lock is released by section 7, which this run now reaches. SEC-3499 F4: root's file is left as it was.
        for single, now in ((1, None), (1, "shared"), ('""', "single-owner")):
            with self.subTest(single=single, now=now):
                out = self.run_block(single, now, ksm="absent")
                self.assertIn("rc=0", out)
                self.assertIn("WARN page merging: this kernel has no KSM", out)
                self.assertIn("install goes on", out)
                self.assertNotIn("KSM enable", out)
                self.assertNotIn("DOIT", out)
                self.assertIn(f"file={now or 'none'} ", out)

    def test_a_ksm_this_root_cannot_write_warns_and_the_install_goes_on(self) -> None:
        # SEC-3499 F1: an unprivileged container sees the host's /sys/kernel/mm/ksm, owned by the overflow uid. Not root:
        # a 0444 run file; root: a read-only bind, where the kernel lets this root make one
        import subprocess

        if (
            os.geteuid() == 0
            and subprocess.run(
                ["unshare", "-m", "true"], capture_output=True
            ).returncode
        ):
            self.skipTest(
                "root here cannot make a mount namespace for the read-only bind"
            )
        for single, now in ((1, None), ('""', "single-owner")):
            with self.subTest(single=single, now=now):
                out = self.run_block(single, now, ksm="ro")
                self.assertIn("rc=0", out)
                self.assertIn("WARN page merging: ", out)
                self.assertIn("/run is not writable here", out)
                self.assertIn("install goes on", out)
                self.assertNotIn("KSM enable", out)
                self.assertIn(f"file={now or 'none'} ", out)

    def test_default_install_changes_nothing(self) -> None:
        for now in (None, "shared"):
            out = self.run_block('""', now)
            self.assertNotIn("DOIT", out)
            self.assertNotIn("KSM", out)

    def test_upgrade_keeps_the_choice(self) -> None:
        out = self.run_block('""', "single-owner")
        self.assertIn("DOIT Page merging for devices (single-owner box)", out)
        self.assertIn("file=single-owner 0o644", out)

    def test_no_single_owner_turns_it_off(self) -> None:
        out = self.run_block(0, "single-owner")
        self.assertIn("DOIT Page merging off", out)
        self.assertIn("KSM disable --no-persist", out)
        self.assertIn("file=shared 0o644", out)
        self.assertNotIn("DOIT", self.run_block(0))

    def test_no_single_owner_writes_shared_before_it_disables(self) -> None:
        # SEC-3499 F3: a failed disable leaves the file `shared`, so new launches stop marking whatever ksmd still does
        out = self.run_block(0, "single-owner", disable_rc=1)
        self.assertIn("rc=1", out)
        self.assertIn("KSM disable --no-persist", out)
        self.assertIn("file=shared 0o644", out)
        self.assertNotIn("install goes on", out)

    def test_warnings_are_repeated_at_the_end(self) -> None:
        # SEC-3499 F4: the closing block lists each WARN once, with its detail, after "Frostline is installed"
        import subprocess

        body = "".join(self.function(n) for n in ("say", "warn", "warn_summary"))
        script = (
            'WARNS=(); LOG=/x/install.log; Y=; N=; B=; D=; WARNM="!"; log() { :; }\n'
            + body
            + 'warn "page merging" "no KSM"; warn "kit" "no kit"; warn "page merging" "no KSM"; echo END; warn_summary\n'
        )
        out = subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, timeout=30
        ).stdout
        tail = out.split("END\n", 1)[1]
        self.assertIn("Warnings", tail)
        self.assertIn("/x/install.log", tail)
        self.assertEqual(tail.count("page merging: no KSM"), 1)
        self.assertIn("kit: no kit", tail)
        # SEC-3499-delta D1: a detail another account chose (a process name) reaches root's terminal without control bytes
        hostile = (
            'WARNS=(); LOG=/x/install.log; Y=; N=; B=; D=; WARNM="!"; log() { :; }\n'
            + body
            + "warn \"retired kit\" $'PID 7 \\e[2K\\e]0;t\\a\\tx\\x7f of u'; echo END; warn_summary\n"
        )
        tail = subprocess.run(
            ["bash", "-c", hostile], capture_output=True, text=True, timeout=30
        ).stdout.split("END\n", 1)[1]
        self.assertIn("retired kit: PID 7 [2K]0;tx of u", tail)
        self.assertFalse(
            any(ord(c) < 32 and c != "\n" or ord(c) == 127 for c in tail), repr(tail)
        )
        quiet = "WARNS=(); log() { :; }\n" + body + "warn_summary\n"
        self.assertEqual(
            subprocess.run(
                ["bash", "-c", quiet], capture_output=True, text=True, timeout=30
            ).stdout,
            "",
        )
        s = self.INSTALL.read_text()
        self.assertEqual(s.count("\nwarn_summary\n"), 1)
        self.assertLess(s.index("Frostline is installed"), s.index("\nwarn_summary\n"))

    def test_a_link_at_the_path_is_replaced_not_written_through(self) -> None:
        out = self.run_block(1, link=True)  # SEC-3482 FU-1
        self.assertIn("file=single-owner 0o644", out)
        self.assertIn("kept='keep\\n'", out)

    def test_a_fifo_or_a_huge_file_is_not_read_as_the_admins_choice(self) -> None:
        # SEC-3499-delta D3: a FIFO is not opened (the read would wait for a writer), and a huge file is read 32 bytes at most
        # (a whole read of 16 GiB takes far longer than the timeout); either way nothing changes
        for special in ("fifo", "huge"):
            with self.subTest(special=special):
                out = self.run_block('""', special=special, timeout=8)
                self.assertIn("rc=0", out)
                self.assertNotIn("DOIT", out)
                self.assertIn("install goes on", out)

    def test_a_link_is_not_read_as_the_admins_choice(self) -> None:
        # SEC-3499 F5: the read follows no link (nor a FIFO), as readahead_policy's does: an upgrade without a flag changes nothing
        out = self.run_block('""', link=True, link_text="single-owner\n")
        self.assertIn("rc=0", out)
        self.assertNotIn("DOIT", out)
        self.assertNotIn("KSM", out)
        self.assertIn("file=link", out)

    def test_the_installer_calls_it_once_before_the_core_starts(self) -> None:
        s = self.INSTALL.read_text()
        call = "\nksm_policy /etc/frostline /sys/kernel/mm/ksm\n"
        self.assertEqual(s.count(call), 1)
        self.assertLess(s.index(call), s.index("# ---- 7. the account's units"))
        self.assertLess(
            s.index("\nhold_core() {"), s.index(call)
        )  # held here, so a stop would keep the lock
        self.assertLess(
            s.index(call), s.index('doit "Release the Frostline core switch lock"')
        )

    def test_tool_ships_in_the_kit(self) -> None:
        self.assertIn(
            "'frostline_ksm.py'", (TOOLS.parent / "kit" / "make_kit412.py").read_text()
        )


if __name__ == "__main__":
    unittest.main()
