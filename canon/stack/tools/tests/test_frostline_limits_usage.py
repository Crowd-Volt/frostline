"""The limits and usage extensions against a fake public CLI: what they read, how they join it, and what they print."""

import datetime
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parents[1]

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


class Limits(Extension):
    def test_reads_each_limit_where_it_is_enforced(self) -> None:
        self.answer(
            ["status"],
            {
                "ok": True,
                "config": {"resources": {"max_devices": 8, "max_from": "cpus"}},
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
        self.assertIn("8 devices on this box (the box's CPUs)", text)
        self.assertIn("10 calls at once for your account", text)
        self.assertIn("ALPHA-KNOWN-ISSUES.md", text)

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


if __name__ == "__main__":
    unittest.main()
