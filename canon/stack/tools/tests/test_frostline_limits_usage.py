"""The limits and usage extensions against a fake public CLI: what they read, how they join it, and what they print."""

import ast
import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_limits as L  # noqa: E402
import frostline_memshare as M  # noqa: E402
import frostline_nsproto as proto  # noqa: E402

# The fake answers `frostline --json ARGV...` from FAKE_DIR/<argv joined by _>.json, and logs each argv to FAKE_DIR/calls.
FAKE = r"""
import json, os, sys
from pathlib import Path
root = Path(os.environ['FAKE_DIR'])
argv = sys.argv[1:]
assert argv[0] == '--json', argv
with open(root / 'calls', 'a') as f:
    f.write(' '.join(argv[1:]) + '\n')
answer = root / ('_'.join(argv[1:]) + '.json')
if not answer.is_file():
    print(json.dumps({'ok': False, 'error': 'not-found', 'message': 'no such thing: ' + ' '.join(argv[1:])}))
    sys.exit(1)
sys.stdout.write(answer.read_text())
"""


def iso(delta_h: float) -> str:
    t = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=delta_h)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def kit_tree(root: Path) -> Path:
    """an installed kit's layout under ROOT: libexec/frostline, and stack/tools holding this source tree's shared extension module
    only when make_kit412.py's TOOLS ships it (as the kit does)"""
    tree = ast.parse((TOOLS.parent / "kit" / "make_kit412.py").read_text())
    shipped = next(
        ast.literal_eval(n.value)
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(getattr(t, "id", None) == "TOOLS" for t in n.targets)
    )
    kit = root / "kit"
    (kit / "libexec/frostline").mkdir(parents=True)
    (kit / "stack/tools").mkdir(parents=True)
    if "frostline_memshare.py" in shipped:
        (kit / "stack/tools/frostline_memshare.py").write_bytes(
            (TOOLS / "frostline_memshare.py").read_bytes()
        )
    return kit


class Extension(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.fake = self.root / "frostline"
        self.fake.write_text(f"#!{sys.executable}\n" + FAKE)
        self.fake.chmod(0o755)

    def answer(self, argv: list[str], doc: dict[str, Any]) -> None:
        (self.root / ("_".join(argv) + ".json")).write_text(json.dumps(doc))

    def run_ext(self, name: str, *flags: str) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(self.root),
            "FROSTLINE_BIN": str(self.fake),
            "FAKE_DIR": str(self.root),
        }
        return subprocess.run(
            [sys.executable, str(TOOLS / name), *flags],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def calls(self) -> list[str]:
        return (self.root / "calls").read_text().splitlines()


class MemoryShare(Extension):
    """F2 (CI proof, 12-05): `limits` showed no memory limit while the account had 5 GiB of a 31 GiB box"""

    REPLY = {
        "ok": True,
        "free": True,
        "held": 2,
        "slots": 6,
        "memory_share": 5437943808,
        "memory_cap": 30210801664,
        "memory_devices": 3,
        "members": 5,
        "total_slots": 30,
        "box_memory": 33567559680,
    }

    def rows(
        self, reply: object = None, error: Exception | None = None
    ) -> list[dict[str, Any]]:
        self.answer(["status"], {"ok": True, "config": {"resources": {}}})
        self.answer(["device", "list"], {"ok": True, "live": 2})
        env = {"FAKE_DIR": str(self.root)}
        with (
            mock.patch.object(proto, "call", return_value=reply, side_effect=error),
            mock.patch.dict(os.environ, env),
        ):
            return L.limits(str(self.fake))

    def test_the_share_is_a_row_with_where_it_comes_from_and_how_to_raise_it(
        self,
    ) -> None:
        rows = self.rows(self.REPLY)
        row = rows[0]
        self.assertEqual(
            (row["name"], row["scope"], row["value"], row["fits"], row["used"]),
            ("memory", "account", 5.1, 3, 2),
        )
        self.assertEqual(
            row["source"],
            "6 of 30 device slots among 5 members of the box's 31.3 GiB",
        )
        self.assertIn("sudo frostline team remove NAME", row["raise"])
        text = "\n".join(L.lines(rows))
        self.assertIn("5.1 GiB share for your account, at most 3 devices in it (", text)
        for said in (
            "upper bound for light apps",
            "about 4.5 GiB a device",
            "frostline usage --since 24h --by app",
            "WARNING",
        ):
            self.assertIn(said, text)
            self.assertIn(said, row["note"])
        self.assertNotIn("fit", text)
        self.assertIn("2 up", text)

    def test_the_installed_extension_reads_the_share_from_the_kits_own_module(
        self,
    ) -> None:
        # lab 5, 12-06: `No module named 'frostline_nsproto'`. The kit installs the script as libexec/frostline/frostline-limits
        # and runs it from an open descriptor; the module is in the kit's stack/tools.
        kit = kit_tree(self.root)
        installed = kit / "libexec/frostline/frostline-limits"
        installed.write_bytes((TOOLS / "frostline_limits.py").read_bytes())
        (kit / "stack/tools/frostline_nsproto.py").write_text(
            "class ProtocolError(Exception):\n    pass\n"
            f"def call(op, timeout=0):\n    assert op == 'slot.status'\n    return {self.REPLY!r}\n"
        )
        self.answer(["status"], {"ok": True, "config": {"resources": {}}})
        self.answer(["device", "list"], {"ok": True, "live": 0})
        with open(installed, "rb") as script:
            done = subprocess.run(
                [sys.executable, "-I", "-B", f"/proc/self/fd/{script.fileno()}"],
                pass_fds=[script.fileno()],
                env={
                    "PATH": "/usr/bin:/bin",
                    "FROSTLINE_BIN": str(self.fake),
                    "FAKE_DIR": str(self.root),
                },
                capture_output=True,
                text=True,
                timeout=60,
            )
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn(
            "5.1 GiB share for your account, at most 3 devices in it", done.stdout
        )

    PRESSURE = {
        "psi": True,
        "samples": 12,
        "memory_current": 5 * (1 << 30),
        "memory_high": int(5.1 * (1 << 30)),
        "memory_some_avg60": 4.0,
        "io_some_avg60": 46.0,
        "peak_avg60_1h": 48.0,
        "high_events_5m": 9,
        "warn": "your devices are re-reading files: run fewer devices",
    }

    def test_the_slices_own_pressure_is_shown_with_its_numbers_and_the_warning(
        self,
    ) -> None:
        rows = self.rows(dict(self.REPLY, pressure=self.PRESSURE))
        self.assertEqual(rows[0]["pressure"]["high_events_5m"], 9)
        text = "\n".join(L.lines(rows))
        for said in (
            "pressure: memory 4%, disk reads 46% of the last minute stalled (hour peak 48%)",
            "5.0 GiB held of 5.1 GiB before reclaim starts; at that limit 9 time(s) in 5 minutes",
            "WARNING: your devices are re-reading files",
        ):
            self.assertIn(said, text)
        calm = dict(self.PRESSURE, warn="", io_some_avg60=1.0, high_events_5m=0)
        self.assertNotIn(
            "WARNING: ", "\n".join(L.lines(self.rows(dict(self.REPLY, pressure=calm))))
        )

    def test_no_psi_is_said_and_an_older_arbiter_adds_nothing(self) -> None:
        text = "\n".join(
            L.lines(self.rows(dict(self.REPLY, pressure={"psi": False, "warn": ""})))
        )
        self.assertIn("pressure: not reported (this kernel has no PSI", text)
        self.assertNotIn("pressure:", "\n".join(L.lines(self.rows(self.REPLY))))
        self.assertEqual(L.pressure_lines(None), [])

    def test_a_box_that_lends_nothing_says_so_and_why(self) -> None:
        """root 12-09: a member sees that the box lends no memory past a share, and the bound that does not hold."""
        why = "kernel.shm_rmid_forced is not 1"
        rows = self.rows(dict(self.REPLY, lending_off=why))
        self.assertEqual(rows[0]["lending_off"], why)
        text = "\n".join(L.lines(rows))
        self.assertIn(f"lending: off ({why}): your ceiling is your share", text)
        self.assertNotIn("lending:", "\n".join(L.lines(self.rows(self.REPLY))))

    def test_a_personal_box_or_no_arbiter_has_no_memory_row(self) -> None:
        self.assertEqual(self.rows({"ok": True, "free": True}), [])
        self.assertEqual(self.rows(error=ConnectionRefusedError()), [])
        self.assertEqual(self.rows(dict(self.REPLY, memory_share=True)), [])


class TeamSlots(Extension):
    """lab 7, 12-07: `limits` said 8 devices (the box's CPUs) while team.json capped the box at 4 and the account at 6, the caps the
    arbiter's spawn refused four launches past"""

    REPLY = dict(
        MemoryShare.REPLY,
        held=6,
        slots=6,
        box_held=4,
        box_slots=4,
        free=False,
        code="slots",
    )

    def rows(self, reply: object) -> list[dict[str, Any]]:
        self.answer(
            ["status"],
            {
                "ok": True,
                "config": {
                    "resources": {"max_devices": 8, "max_from": "FROSTLINE_MAX_DEVICES"}
                },
            },
        )
        self.answer(["device", "list"], {"ok": True, "live": 6})
        with (
            mock.patch.object(proto, "call", return_value=reply),
            mock.patch.dict(os.environ, {"FAKE_DIR": str(self.root)}),
        ):
            return L.limits(str(self.fake))

    def test_the_enforced_slots_come_first_with_where_they_are_set(self) -> None:
        rows = self.rows(self.REPLY)
        devices = [
            (r["scope"], r["value"], r["used"], r["source"])
            for r in rows
            if r["name"] == "devices"
        ]
        self.assertEqual(
            devices,
            [
                ("box", 4, 4, "box_slots in /etc/frostline/team.json"),
                ("account", 6, 6, "your slots in /etc/frostline/team.json"),
                ("core", 8, 6, "FROSTLINE_MAX_DEVICES"),
            ],
        )
        self.assertEqual(
            rows[0]["raise"], "an administrator: sudo frostline team box --slots N"
        )
        self.assertEqual(
            rows[1]["raise"], "an administrator: sudo frostline team set NAME --slots N"
        )
        text = "\n".join(L.lines(rows))
        self.assertIn(
            "4 devices on this box (box_slots in /etc/frostline/team.json)", text
        )
        self.assertIn(
            "6 devices for your account (your slots in /etc/frostline/team.json)", text
        )
        self.assertIn("8 devices for your core (FROSTLINE_MAX_DEVICES)", text)
        self.assertNotIn("8 devices on this box", text)

    def test_a_personal_box_keeps_the_cores_cap_as_the_boxs(self) -> None:
        rows = self.rows({"ok": True, "free": True})
        self.assertEqual(
            [(r["name"], r["scope"], r["value"]) for r in rows], [("devices", "box", 8)]
        )

    def test_no_arbiter_keeps_the_cores_cap_as_the_boxs(self) -> None:
        self.answer(
            ["status"],
            {
                "ok": True,
                "config": {
                    "resources": {"max_devices": 8, "max_from": "FROSTLINE_MAX_DEVICES"}
                },
            },
        )
        self.answer(["device", "list"], {"ok": True, "live": 0})
        with (
            mock.patch.object(proto, "call", side_effect=ConnectionRefusedError()),
            mock.patch.dict(os.environ, {"FAKE_DIR": str(self.root)}),
        ):
            rows = L.limits(str(self.fake))
        self.assertEqual([(r["scope"], r["value"]) for r in rows], [("box", 8)])


class Limits(Extension):
    def test_reads_each_limit_where_it_is_enforced(self) -> None:
        self.answer(
            ["status"],
            {
                "ok": True,
                "config": {
                    "resources": {"max_devices": 8, "max_from": "FROSTLINE_MAX_DEVICES"}
                },
            },
        )
        self.answer(
            ["device", "list"],
            {
                "ok": True,
                "live": 3,
                "limits": [
                    {"name": "calls", "scope": "account", "value": 10, "used": 2}
                ],
            },
        )
        out = self.run_ext("frostline_limits.py", "--json")
        self.assertEqual(out.returncode, 0, out.stderr)
        doc = json.loads(out.stdout)
        self.assertEqual(
            [(r["name"], r["value"], r["used"]) for r in doc["limits"]],
            [("devices", 8, 3), ("calls", 10, 2)],
        )
        self.assertIn("FROSTLINE_MAX_DEVICES", doc["limits"][0]["raise"])
        self.assertEqual(
            sorted(self.calls()), ["device list", "status"]
        )  # two reads, nothing recomputed
        text = self.run_ext("frostline_limits.py").stdout
        self.assertIn("8 devices on this box (FROSTLINE_MAX_DEVICES)", text)
        self.assertIn("10 calls at once for your account", text)
        self.assertRegex(
            text, r"(?m)^calls .* 2 open$"
        )  # the list takes no place of the calls it counts
        self.assertIn("ALPHA-KNOWN-ISSUES.md", text)

    def test_the_count_that_the_memory_carries_and_what_opens_it(self) -> None:
        self.answer(["status"], {"ok": True, "config": {"resources": {}}})
        for more, source, way in (
            ({"opened": False}, "what the box's memory carries", "echo memory | sudo"),
            (
                {"opened": False, "ignored": "it holds another word"},
                "the setting does not count: it holds another word",
                "echo memory | sudo",
            ),
            ({"opened": True}, "the memory refuses first", "sudo rm "),
        ):
            row = {"name": "devices", "scope": "account", "value": 47, "used": 2}
            self.answer(
                ["device", "list"], {"ok": True, "live": 2, "limits": [{**row, **more}]}
            )
            text = self.run_ext("frostline_limits.py").stdout
            self.assertIn("47 devices for your account", text)
            self.assertIn(source, text)
            self.assertIn(way, text)
            self.assertIn("/etc/frostline/pool/devices", text)

    def test_a_core_without_limits_says_so(self) -> None:
        self.answer(["status"], {"ok": True, "config": {"resources": {}}})
        self.answer(["device", "list"], {"ok": True, "live": 0})
        out = self.run_ext("frostline_limits.py")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("reports no limits", out.stdout)

    def test_a_failed_read_fails_the_command(self) -> None:
        self.answer(["status"], {"ok": True, "config": {}})
        out = self.run_ext("frostline_limits.py", "--json")
        self.assertEqual(out.returncode, 1)
        doc = json.loads(out.stdout)
        self.assertFalse(doc["ok"])
        self.assertIn("no such thing: device list", doc["message"])


class Usage(Extension):
    def setUp(self) -> None:
        super().setUp()
        gib = 1 << 30
        self.answer(
            ["run", "list", "--limit", "20"],
            {
                "ok": True,
                "runs": [
                    {"run": "r-new", "path": "/state/runs/r-new", "changed": iso(1)},
                    {"run": "r-mid", "path": "/state/runs/r-mid", "changed": iso(5)},
                    {
                        "run": "bgcache-1",
                        "path": "/state/runs/bgcache-1",
                        "changed": iso(2),
                        "internal": True,
                    },
                    {"run": "r-old", "path": "/state/runs/r-old", "changed": iso(48)},
                ],
            },
        )
        self.answer(
            ["device", "list", "--all"],
            {
                "ok": True,
                "devices": [
                    {
                        "run": "/state/runs/r-new",
                        "device": "a",
                        "app": "Bark.app",
                        "state": "ready",
                        "usage": {
                            "source": "live",
                            "up_s": 120.0,
                            "cpu_s": 30.5,
                            "mem_bytes": gib,
                            "mem_peak_bytes": 2 * gib,
                        },
                    },
                    {
                        "run": "/state/runs/r-mid",
                        "device": "b",
                        "app": "Bark.app",
                        "state": "ended",
                        "usage": {
                            "source": "stopped",
                            "up_s": 60.0,
                            "cpu_s": 10.0,
                            "mem_peak_bytes": gib,
                        },
                    },
                ],
            },
        )
        self.answer(
            ["run", "show", "r-new"], {"ok": True, "calls": {"count": 40, "failed": 2}}
        )
        # r-mid's run show fails: its device usage stays, its calls are unknown

    def test_rows_join_device_usage_and_calls_by_run(self) -> None:
        out = self.run_ext("frostline_usage.py", "--json")
        self.assertEqual(out.returncode, 0, out.stderr)
        doc = json.loads(out.stdout)
        rows = {r["key"]: r for r in doc["rows"]}
        self.assertEqual(
            list(rows), ["r-new", "r-mid"]
        )  # the window is 24 h, and the kit's own runs are not yours
        self.assertEqual(
            (
                rows["r-new"]["device_s"],
                rows["r-new"]["cpu_s"],
                rows["r-new"]["calls"],
                rows["r-new"]["failed"],
            ),
            (120.0, 30.5, 40, 2),
        )
        self.assertEqual(
            (rows["r-mid"]["usage_source"], rows["r-mid"]["calls"]), ("stopped", None)
        )
        self.assertEqual(
            (
                doc["total"]["runs"],
                doc["total"]["cpu_s"],
                doc["total"]["calls"],
                doc["total"]["mem_peak_bytes"],
            ),
            (2, 40.5, 40, 2 << 30),
        )
        self.assertNotIn("run show bgcache-1", self.calls())

    def test_usage_adds_the_same_pressure_lines_limits_prints(self) -> None:
        import frostline_usage as U

        reply = dict(MemoryShare.REPLY, pressure=MemoryShare.PRESSURE)
        with mock.patch.object(M, "slot_status", return_value=reply):
            pressure, lines = U.memory_pressure()
        self.assertEqual(pressure, MemoryShare.PRESSURE)
        self.assertEqual(lines, L.pressure_lines(MemoryShare.PRESSURE))
        self.assertTrue(lines[-1].startswith("WARNING: your devices are re-reading"))
        with mock.patch.object(M, "slot_status", return_value=None):
            self.assertEqual(U.memory_pressure(), (None, []))
        # no arbiter at all (the real call, nothing listening): a usage table and no pressure lines
        doc = json.loads(self.run_ext("frostline_usage.py", "--json").stdout)
        self.assertEqual((doc["pressure"], doc["memory_pressure"]), (None, []))

    def test_usage_says_so_when_the_kit_lacks_the_limits_module(self) -> None:
        import frostline_usage as U

        with mock.patch.dict(sys.modules, {"frostline_memshare": None}):
            pressure, lines = U.memory_pressure()
        self.assertIsNone(pressure)
        self.assertEqual(len(lines), 1)
        self.assertIn("no frostline_memshare module", lines[0])

    def test_the_installed_usage_shows_pressure_from_the_kits_own_modules(self) -> None:
        # REV-2238 finding 1: the kit installs usage as libexec/frostline/frostline-usage and runs it from an open descriptor;
        # frostline_memshare must be among the tools the kit ships in stack/tools (make_kit412.py TOOLS), or usage shows no pressure.
        kit = kit_tree(self.root)
        installed = kit / "libexec/frostline/frostline-usage"
        installed.write_bytes((TOOLS / "frostline_usage.py").read_bytes())
        reply = dict(MemoryShare.REPLY, pressure=MemoryShare.PRESSURE)
        (kit / "stack/tools/frostline_nsproto.py").write_text(
            "class ProtocolError(Exception):\n    pass\n"
            f"def call(op, timeout=0):\n    assert op == 'slot.status'\n    return {reply!r}\n"
        )
        with open(installed, "rb") as script:
            done = subprocess.run(
                [sys.executable, "-I", "-B", f"/proc/self/fd/{script.fileno()}"],
                pass_fds=[script.fileno()],
                env={
                    "PATH": "/usr/bin:/bin",
                    "FROSTLINE_BIN": str(self.fake),
                    "FAKE_DIR": str(self.root),
                },
                capture_output=True,
                text=True,
                timeout=60,
            )
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("pressure: memory 4%, disk reads 46%", done.stdout)
        self.assertIn("WARNING: your devices are re-reading", done.stdout)

    def test_by_app_sums_time_and_takes_the_largest_peak(self) -> None:
        doc = json.loads(
            self.run_ext(
                "frostline_usage.py", "--json", "--by", "app", "--since", "7d"
            ).stdout
        )
        self.assertEqual(
            [
                (r["key"], r["runs"], r["device_s"], r["mem_peak_bytes"])
                for r in doc["rows"]
            ],
            [("Bark", 2, 180.0, 2 << 30), ("(none)", 1, None, None)],
        )

    def test_the_table_shows_minutes_and_gib(self) -> None:
        text = self.run_ext("frostline_usage.py").stdout
        self.assertRegex(text, r"r-new\s+2\.0\s+30\.5\s+2\.0 GiB\s+40\s+2")
        self.assertRegex(text, r"r-mid\s+1\.0\s+10\.0\s+1\.0 GiB\s+-\s+-")

    def test_bad_flags_are_refused_before_any_read(self) -> None:
        for flags in (["--since", "yesterday"], ["--runs", "0"], ["--runs", "201"]):
            out = self.run_ext("frostline_usage.py", *flags)
            self.assertEqual(out.returncode, 2, flags)
        self.assertFalse((self.root / "calls").exists())


class Packed(unittest.TestCase):
    def test_both_extensions_are_packed_and_public(self) -> None:
        maker = (TOOLS.parent / "kit/make_kit412.py").read_text()
        for name in ("limits", "usage"):
            self.assertIn(
                f"put('libexec/frostline/frostline-{name}', S / 'tools/frostline_{name}.py', mode=0o755)",
                maker,
            )
            self.assertIn(
                f"put('libexec/frostline/{name}.ext.json', S / 'tools/{name}.ext.json', mode=0o644)",
                maker,
            )
            self.assertTrue(
                json.loads((TOOLS / f"{name}.ext.json").read_text())["public"]
            )
        self.assertIn(
            "'frostline_memshare.py'", maker
        )  # in TOOLS (stack/tools), and nowhere else
        self.assertEqual(maker.count("frostline_memshare"), 1)


if __name__ == "__main__":
    unittest.main()
