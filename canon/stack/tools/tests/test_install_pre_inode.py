"""An update from a kit that recorded a session's supervisor by pid alone to one that knows it by its pidfs inode (#2134): the new
core judges such a record's supervisor gone (service.Judge: pid without ino), so it would mark a running device failed and give its
slot away. install.sh refuses that one switch while any account's device runs on such a record (PRE_INODE_LIVE_PY), the same way
it refuses to move the old layout with devices up."""

import json
import os
import re
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "kit" / "install.sh"


def snippet(name: str) -> str:
    m = re.search(rf"^{name}='\n(.*?)^'\n", INSTALL.read_text(), re.S | re.M)
    assert m, f"{name} not found in install.sh"
    return m.group(1)


def kit_jobs() -> str:
    """install.sh's one list of the kit's own launches, as the snippets read it from their environment"""
    m = re.search(r"^KIT_JOBS='(.*)'$", INSTALL.read_text(), re.M)
    assert m, "KIT_JOBS not found in install.sh"
    return m.group(1)


class PreInodeSessions(unittest.TestCase):
    def test_only_a_running_record_without_an_inode_holds_the_switch(self) -> None:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        ended = subprocess.Popen(["true"])
        ended.wait()
        docs = {
            "pre-inode": {"id": "a", "supervisor_pid": os.getpid(), "boot_id": boot},
            "has-inode": {
                "id": "b",
                "supervisor_pid": os.getpid(),
                "supervisor_ino": 9,
                "boot_id": boot,
            },
            "ended": {
                "id": "c",
                "supervisor_pid": os.getpid(),
                "state": "ended",
                "boot_id": boot,
            },
            "gone": {"id": "d", "supervisor_pid": ended.pid, "boot_id": boot},
            "last-boot": {"id": "e", "supervisor_pid": os.getpid(), "boot_id": "x"},
        }
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "control-socket").mkdir()
            db = sqlite3.connect(Path(d) / "control-socket" / "tap-state.sqlite")
            db.execute(
                "CREATE TABLE session_docs (device TEXT PRIMARY KEY, doc TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT INTO session_docs VALUES (?, ?)",
                [(k, json.dumps(v)) for k, v in docs.items()],
            )
            db.commit()
            db.close()
            out = subprocess.run(
                ["python3", "-I", "-c", snippet("PRE_INODE_LIVE_PY"), d],
                capture_output=True,
                text=True,
                check=True,
                env=dict(os.environ, KIT_JOBS=kit_jobs()),
            )
        self.assertEqual(out.stdout.split(), ["pre-inode"])

    def test_the_old_kits_own_background_jobs_do_not_hold_the_switch(self) -> None:
        """The installer stops the old kit's own jobs on bgcache itself (stop_old_cache_session, after this check), so for the
        account it stops them for they are not devices that hold the switch (canary-lite 12-07: upgrade-warm and upgrade-order
        refused with `up now: bgcache`). Any other session on bgcache, and another member's jobs, still do."""
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()

        def live(sid: str) -> dict[str, object]:
            return {"id": sid, "supervisor_pid": os.getpid(), "boot_id": boot}

        def run(docs: dict[str, dict[str, object]], *extra: str) -> list[str]:
            with tempfile.TemporaryDirectory() as d:
                (Path(d) / "control-socket").mkdir()
                db = sqlite3.connect(Path(d) / "control-socket" / "tap-state.sqlite")
                db.execute(
                    "CREATE TABLE session_docs (device TEXT PRIMARY KEY, doc TEXT NOT NULL)"
                )
                db.executemany(
                    "INSERT INTO session_docs VALUES (?, ?)",
                    [(k, json.dumps(v)) for k, v in docs.items()],
                )
                db.commit()
                db.close()
                return subprocess.run(
                    ["python3", "-I", "-c", snippet("PRE_INODE_LIVE_PY"), d, *extra],
                    capture_output=True,
                    text=True,
                    check=True,
                    env=dict(os.environ, KIT_JOBS=kit_jobs()),
                ).stdout.split()

        for sid in (
            "bgcache-20261207T134333",
            "lsprep-20261207T134333",
            "prewarm-20261207T134333-abc123",
            "prewarm-order-cde0fb0d-1796651034",
            "prewarm-order-again-cde0fb0d-1796651034",
        ):
            docs = {"bgcache": live(sid), "app": live("agent-x")}
            self.assertEqual(run(docs, "own-jobs"), ["app"], sid)
            self.assertEqual(run(docs), ["app", "bgcache"], sid)  # another member's
        self.assertEqual(
            run({"bgcache": live("agent-20261207T134333-1-bgcache")}, "own-jobs"),
            ["bgcache"],
        )  # not one of the kit's jobs: the installer does not stop it
        self.assertEqual(
            run({"other": live("bgcache-20261207T134333")}, "own-jobs"), ["other"]
        )  # a job's name on another device is a device
        # one rule for "the kit's own job": the stop and this check read the same list (KIT_JOBS), and nothing else names it
        for name in ("PRE_INODE_LIVE_PY", "STOP_BG_SESSION_PY"):
            self.assertIn(
                're.fullmatch(os.environ.get("KIT_JOBS") or r"(?!)"', snippet(name)
            )
        self.assertEqual(INSTALL.read_text().count(kit_jobs()), 1)
        self.assertIn(
            'KIT_JOBS="$KIT_JOBS" python3 -I -c "$PRE_INODE_LIVE_PY"',
            INSTALL.read_text(),
        )
        # only the account whose warm-up the installer stops gets the skip, and it reaches the check
        loop = INSTALL.read_text()
        loop = loop[loop.index("inode_accounts=$RUN_ACCOUNT") :]
        loop = loop[: loop.index("done <<<")]
        self.assertEqual(loop.count("own=own-jobs"), 1)
        self.assertIn(
            '[ "$acct" != "$RUN_ACCOUNT" ] || { st=$RUN_STATE; own=own-jobs; }', loop
        )
        self.assertIn('own=""; [ "$acct" != "$RUN_ACCOUNT" ]', loop)
        self.assertIn('python3 -I -c "$PRE_INODE_LIVE_PY" "$st" ${own:+"$own"} ', loop)

    def test_the_switch_is_checked_for_every_account_when_the_old_kit_has_no_inodes(
        self,
    ) -> None:
        text = INSTALL.read_text()
        self.assertRegex(
            text, r'grep -q supervisor_ino "\$old_kit/stack/tools/frostline_core\.py"'
        )
        self.assertIn(
            'bad "devices up"', text[text.index('PRE_INODE_LIVE_PY" ') :][:600]
        )
        # set -u: the accounts it reads are named before it, and nothing of the old kit is stopped before it refuses
        check = text.index('grep -q supervisor_ino "$old_kit')
        self.assertLess(
            text.index("RUN_STATE=${OLD_STATE:-$STATE}; RUN_ACCOUNT="), check
        )
        self.assertLess(
            check, text.index('"Reconcile the background shared-cache job"')
        )
        self.assertLess(check, text.index('"Hold the Frostline core for the switch"'))


if __name__ == "__main__":
    unittest.main()
