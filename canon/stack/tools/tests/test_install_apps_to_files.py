"""Rolling back to a kit from before the app records: install.sh writes the rows of the state store out as the three files an older
kit reads beside each app (APPS_TO_FILES_PY) and empties the table, and does so only when the kit being replaced has the records
and the one being activated does not (apps_for_old_kit). The table is the one the core's migration makes: its statement is read
from canon/go/adapters/sqlite/schema.go."""

import json
import os
import re
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "kit" / "install.sh"
SCHEMA = (
    Path(__file__).resolve().parents[3] / "go" / "adapters" / "sqlite" / "schema.go"
)


def snippet(name: str) -> str:
    m = re.search(rf"^{name}='\n(.*?)^'\n", INSTALL.read_text(), re.S | re.M)
    assert m, f"{name} not found in install.sh"
    return m.group(1)


def table() -> str:
    m = re.search(
        r"`(CREATE TABLE app_records \(.*?\) WITHOUT ROWID)`", SCHEMA.read_text(), re.S
    )
    assert m, "the app_records migration is not in schema.go"
    return m.group(1)


class Export(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        (self.state / "control-socket").mkdir()
        self.db = sqlite3.connect(self.state / "control-socket" / "tap-state.sqlite")
        self.db.execute(
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL) WITHOUT ROWID"
        )
        self.db.execute("INSERT INTO meta VALUES ('legacy_apps_imported', 1)")
        self.db.execute(table())
        for folder in ("Demo.app", "alice/Mine.app"):
            (self.state / "apps" / folder).mkdir(parents=True)

    def run_export(self) -> subprocess.CompletedProcess[str]:
        self.db.commit()
        return subprocess.run(
            ["python3", "-I", "-c", snippet("APPS_TO_FILES_PY"), str(self.state)],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_the_rows_become_the_files_an_older_kit_reads_and_the_table_is_emptied(
        self,
    ) -> None:
        self.db.executemany(
            "INSERT INTO app_records (entry, added_by, source, launch, updated) VALUES (?, ?, ?, ?, 0)",
            [
                (
                    "Demo",
                    "alice",
                    '{"sig":"tree:1","copy":"c","at":5}',
                    '{"recipe":{"minutes":5,"_owner":"alice"}}',
                ),
                ("alice/Mine", None, None, '{"recipe":{}}'),
                ("Gone", "bob", None, None),  # its app is not in the registry any more
                ("a/b/c", "bob", None, None),
                ("alice/.hidden", "bob", None, None),
            ],
        )
        done = self.run_export()
        self.assertEqual(done.returncode, 0, done.stderr)
        apps = self.state / "apps"
        self.assertEqual(
            json.loads((apps / "Demo.added.json").read_text()), {"by": "alice"}
        )
        self.assertEqual(
            (apps / "Demo.added.json").read_text(), '{"by": "alice"}\n'
        )  # as json.dumps(sort_keys=True) wrote it
        self.assertEqual(
            json.loads((apps / "Demo.source.json").read_text())["sig"], "tree:1"
        )
        self.assertEqual(
            json.loads((apps / "Demo.launch.json").read_text())["recipe"]["minutes"], 5
        )
        self.assertEqual(
            json.loads((apps / "alice" / "Mine.launch.json").read_text()),
            {"recipe": {}},
        )
        self.assertFalse(
            (apps / "alice" / "Mine.added.json").exists()
        )  # no adder is no file
        self.assertEqual(
            sorted(p.name for p in apps.iterdir() if p.suffix == ".json"),
            ["Demo.added.json", "Demo.launch.json", "Demo.source.json"],
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM app_records").fetchone()[0], 0
        )
        self.assertFalse(
            any(f".{os.getpid()}" in p.name for p in apps.rglob("*"))
        )  # no staging file is left

    def test_no_table_or_no_store_is_nothing_to_write(self) -> None:
        self.db.execute("DROP TABLE app_records")
        self.assertEqual(self.run_export().returncode, 0)
        (self.state / "control-socket" / "tap-state.sqlite").unlink()
        self.assertEqual(self.run_export().returncode, 0)


class Which(unittest.TestCase):
    """apps_for_old_kit runs the export only for a switch from a kit that has the records to one that has not."""

    def run_switch(self, old_has: bool, new_has: bool) -> list[str]:
        with tempfile.TemporaryDirectory() as d:
            kits = {}
            for name, has in (("old", old_has), ("new", new_has)):
                kit = Path(d) / name
                (kit / "libexec").mkdir(parents=True)
                (kit / "libexec" / "frostline-core").write_bytes(
                    b"\x7fELF\x00"
                    + (b"CREATE TABLE app_records" if has else b"CREATE TABLE owners")
                )
                kits[name] = kit
            fn = re.search(
                r"^apps_for_old_kit\(\)\{[^\n]*\n.*?^\}\n",
                INSTALL.read_text(),
                re.S | re.M,
            )
            assert fn, "apps_for_old_kit not found in install.sh"
            script = (
                'RUN_ACCOUNT=svc RUN_STATE=/state APPS_TO_FILES_PY=PY\ndoit(){ shift; printf "%s\\n" "$*"; }\n'
                + fn.group(0)
                + f'apps_for_old_kit "{kits["old"]}" "{kits["new"]}"\n'
            )
            out = subprocess.run(
                ["bash", "-c", script], capture_output=True, text=True, check=True
            ).stdout
            return out.splitlines()

    def test_only_a_rollback_below_the_records_exports(self) -> None:
        self.assertEqual(
            self.run_switch(True, False), ["sudo -n -u svc python3 -I -c PY /state"]
        )
        for old, new in ((True, True), (False, False), (False, True)):
            self.assertEqual(self.run_switch(old, new), [], (old, new))


if __name__ == "__main__":
    unittest.main()
