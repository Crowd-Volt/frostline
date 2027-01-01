"""run.sh up to the launch, with a small kit of stand-ins that write down when they begin and end: what can run beside another does, and what
needs another waits for it. The stand-ins wait for each other's marks, never for a time that would make a slow machine red."""

import json
import os
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

STACK = Path(__file__).resolve().parents[2]

# every stand-in: LOG gets "NAME begins" and "NAME ends"; `until(NAME)` waits for a mark of another one, `LATE` s at the most
HEAD = """
import json, os, sys, time
LOG, ME = os.environ["LOG"], os.path.basename(sys.argv[0])
def say(what):
    with open(LOG, "a") as out:
        out.write(what + "\\n")
def until(mark, late):
    end = time.monotonic() + late
    while mark not in open(LOG).read().splitlines():
        if time.monotonic() > end:
            return False
        time.sleep(0.005)
    return True
say(ME + " begins")
"""
KIT = {
    # the mount ends only when the build has begun (in the build that looks into the prefix: when it has not)
    "stack/tools/frostline_mount.py": """
        if sys.argv[1] == "tmpfs":
            begun = until("dnssd_reuse.py begins", float(os.environ.get("MOUNT_WAITS", "20")))
            say("mount saw the build: %s" % begun)
        """,
    "stack/tools/frostline_config.py": 'print("2,3")',
    "stack/tools/dnssd_reuse.py": """
        out = sys.argv[sys.argv.index("--out") + 1]
        assert until("frostline_mount.py ends", 20)
        os.makedirs(out)
        open(out + "/build.json", "w").write("{}")
        """,
    "frostline/runtime/arm-dnssd/build.py": """
        out = sys.argv[sys.argv.index("--out") + 1]
        os.makedirs(out)
        open(out + "/build.json", "w").write("{}")
        """,
    # the monitor's first row comes only after the launch has begun
    "stack/tools/monitor.py": """
        say("monitor saw the launch: %s" % until("launch_main.py begins", 20))
        """,
    "stack/runner/launch_main.py": 'say("cpus " + os.environ.get("FROSTLINE_APP_CPUS", "-"))',
    "stack/tools/nsprune.py": "pass",
    "stack/tools/frostline_unit.py": "pass",
}


class Start(unittest.TestCase):
    def run_sh(self, **env: str) -> tuple[list[str], str]:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        top = Path(folder.name)
        for name, body in KIT.items():
            file = top / "kit" / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(HEAD + textwrap.dedent(body) + '\nsay(ME + " ends")\n')
        (top / "state").mkdir()
        (top / "log").touch()
        done = subprocess.run(
            ["bash", str(STACK / "runner/run.sh"), str(top / "run"), "600"],
            env={
                "PATH": os.environ["PATH"],
                "HOME": folder.name,
                "LOG": str(top / "log"),
                "FROSTLINE_HOME": str(top / "kit"),
                "FROSTLINE_STATE": str(top / "state"),
                "FROSTLINE_DEVICE": "d1",
                "RECIPE": "r",
                "RECIPE_SHA": "s",
                "FROSTLINE_LAUNCH_UNIT": "ios-linux-app-h85-I-20261203T061636Z-f1b97d",
                **env,
            },
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        self.phases = [
            json.loads(row)["phase"]
            for row in (top / "run/phases.jsonl").read_text().splitlines()
        ]
        return (top / "log").read_text().splitlines(), done.stdout + done.stderr

    def test_what_needs_nothing_of_another_runs_beside_it(self) -> None:
        log, said = self.run_sh(FROSTLINE_APP_CPUS="4,5")
        self.assertIn("mount saw the build: True", log, said)
        self.assertIn("monitor saw the launch: True", log)
        self.assertLess(
            log.index("dnssd_reuse.py ends"), log.index("launch_main.py begins")
        )  # its record is an argument of the launch
        self.assertLess(
            log.index("frostline_mount.py ends"), log.index("launch_main.py begins")
        )
        self.assertIn("cpus 4,5", log)
        self.assertNotIn(
            "frostline_config.py begins", log
        )  # the supervisor said which processors
        self.assertRegex(said, r"(?m)^prefix=\S+/dn-[0-9a-f]{8}/p$")
        self.assertEqual(
            self.phases[:5],
            [
                "dns-build-start",
                "precheck-done",
                "dns-build-done",
                "launch-start",
                "launch-returned",
            ],
        )

    def test_a_build_that_looks_into_the_prefix_waits_for_its_file_system(self) -> None:
        log, said = self.run_sh(FROSTLINE_DNSSD_REUSE="off", MOUNT_WAITS="0")
        self.assertLess(
            log.index("frostline_mount.py ends"), log.index("build.py begins"), said
        )
        self.assertIn("cpus 2,3", log)  # asked for when nobody said it

    def test_two_starts_have_two_prefixes(self) -> None:
        names = {
            re.findall(r"dn-[0-9a-f]{8}", self.run_sh(FROSTLINE_APP_CPUS="4")[1])[0]
            for _ in range(2)
        }
        self.assertEqual(len(names), 2)


if __name__ == "__main__":
    unittest.main()
