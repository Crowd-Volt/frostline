"""The command `frostline gc` ends its list with removes what the list shows, whatever options were typed."""

import contextlib
import io
import json
import os
import re
import tempfile
import time
import unittest
from collections.abc import Generator
from dataclasses import fields
from pathlib import Path
from typing import Any
from unittest import mock

import frostline_errors as ERR
import frostline_gc as GC
import frostline_human
from _run_gc import F, run_gc
from frostline_commands.specs import GcArgs
from test_native_orphans import dead_pid

HOUR, DAY = 3600.0, 86400.0

# every option that changes the list, with a value that does so in the folder below
TYPED = {
    "snapshots": ["--snapshots"],
    "snapshot_days": ["--snapshot-days", "100"],
    "older_than": ["--older-than", "80.25"],
    "keep": ["--keep", "28"],
    "free_to": ["--free-to", "1000000.0625"],
}


# what lies in the folder: everything, all but the records, the saved snapshots alone
KINDS = ("all", "no records", "saves")


def fill(state: Path, kind: str) -> None:
    """30 run records from 1 to 88 hours old (the newest 20 stay, four more are under 72 hours), three saved snapshots, and one of each thing a killed command leaves behind"""

    def aged(folder: Path, seconds: float) -> None:
        folder.mkdir(parents=True)
        (folder / "data").write_bytes(b"x" * 1000)
        for path in (folder / "data", folder):
            os.utime(path, (time.time() - seconds, time.time() - seconds))

    (state / "runs").mkdir(parents=True)
    for i in range(30 if kind == "all" else 0):
        aged(state / f"runs/20261201-{i:06d}-app", (1 + 3 * i) * HOUR)
    saved = state / "appdata-snapshots/member"
    for days in (40, 60, 120):
        aged(saved / f"login-{days}", days * DAY)
        (saved / f"login-{days}/meta.json").write_text(
            json.dumps({"forked_at": time.time() - days * DAY})
        )
    if kind == "saves":
        return
    aged(saved / ".half.fork-new", 9 * HOUR)
    aged(state / "tmp/fl-read-1", 9 * HOUR)
    copy = state / "frostline-apps/com.example.gone-0123456789ab"
    aged(copy, 9 * HOUR)
    gone = {"bundle_id": "com.example.gone", "app_name": "Gone.app"}
    receipt = json.dumps(gone | {"app": str(state / "apps/Gone.app")})
    (copy / "receipt.json").write_text(receipt)
    aged(state / f"tmp/native-rec-{dead_pid()}-1", 9 * HOUR)


def there(state: Path) -> set[str]:
    return {
        str(path.relative_to(state))
        for place in (
            "runs/*",
            "appdata-snapshots/member/*",
            "tmp/*",
            "frostline-apps/*",
        )
        for path in state.glob(place)
        if not path.name.endswith(".lock")
    }


def listed(state: Path, o: dict[str, Any], with_saves: bool) -> set[str]:
    """what the answer shows as going, by its place in the state folder"""
    paths = [
        *(x["path"] for x in o["candidates"]),
        *(x["path"] for x in o["snapshots"]["stages"]),
        *(x["path"] for x in o.get("native_raw", {}).get("folders", ())),
        *(x["path"] for x in o.get("read_copies", {}).get("folders", ())),
        *(x["path"] for x in o.get("app_copies", {}).get("copies", ())),
    ]
    saves = o["snapshots"]["stale"] if with_saves else []
    return {str(Path(p).relative_to(state)) for p in paths} | {
        f"appdata-snapshots/{x['member']}/{x['name']}" for x in saves
    }


class TheLineRemovesTheList(unittest.TestCase):
    @contextlib.contextmanager
    def state(self, kind: str = "all") -> Generator[Path]:
        with tempfile.TemporaryDirectory(prefix="fl-gc-line-") as folder:
            state = Path(folder).resolve() / "state"
            fill(state, kind)
            with (
                mock.patch.object(F, "RUNS", state / "runs"),
                mock.patch.object(F, "R", state),
                mock.patch.object(F, "APPS", state / "frostline-apps"),
                mock.patch.object(F, "stored_sessions", lambda *_: {}),
                mock.patch.object(F.SS, "run_copies", set),
            ):
                yield state

    def gc(self, words: list[str]) -> tuple[dict[str, Any], str]:
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            o = run_gc(F.parser().parse_args(["gc", *words]))
        return o, said.getvalue()

    def test_every_option_is_in_the_command(self) -> None:
        """`gc --keep 35` listed 5 records and ended with a command that deleted 20; after `--snapshot-days 100` it took every saved login
        older than 30 days"""
        declared = {option.name for option in fields(GcArgs)} - {"dry_run", "yes"}
        self.assertEqual(set(TYPED), declared, "a new option needs a value here")
        caches: dict[str, Any] = {"count": 1, "gb": 1.5}
        everything = [word for words in TYPED.values() for word in words]
        for typed in ([], *TYPED.values(), everything):
            for kind in KINDS:
                for found in ({}, caches):
                    with self.subTest(typed=typed, kind=kind, caches=found):
                        self.follow(typed, kind, found)

    def follow(self, typed: list[str], kind: str, caches: dict[str, Any]) -> None:
        with mock.patch.object(
            GC, "unused_caches", lambda *_, **__: (dict(caches), False)
        ):
            with self.state(kind):
                o, _ = self.gc(typed)
                said = "\n".join(frostline_human.r_gc(F.UIO, ERR.settled(o), None))
            commands = [  # the next step, and the one of the words about the snapshots
                words.split()
                for words in re.findall(
                    r"(?:Next:  frostline |`)gc((?: [^ `\n]+)+)", said
                )
                if "--yes" in words
            ]
            alone = "--snapshots" in typed or (kind == "saves" and not caches)
            self.assertEqual(len(commands), 1 if alone else 2, said)
            # it takes everything above it, not one of the things
            meant = re.findall("removes (?:exactly this list|this list and )", said)
            self.assertEqual(len(meant), len(commands), said)
            fate = "can go" if "--snapshots" in typed else "stay: they are members"
            self.assertRegex(said, f"old snapshots of saved data: [0-9]+ {fate}")
            for command in commands:
                self.assertLessEqual(set(typed), set(command), "as it was typed")
                with self.state(kind) as state:
                    o, _ = self.gc(typed)
                    before = there(state)
                    self.gc(command)
                    self.assertEqual(
                        before - there(state),
                        listed(state, o, "--snapshots" in command),
                        command,
                    )

    def test_an_option_changes_the_list(self) -> None:
        """or the test above would say nothing about it"""
        for typed in ([], *TYPED.values()):
            with self.subTest(typed=typed), self.state() as state:
                o, _ = self.gc(typed)
                plain, _ = self.gc([])
                (self.assertNotEqual if typed else self.assertEqual)(
                    listed(state, o, "--snapshots" in typed),
                    listed(state, plain, False)
                    if typed != TYPED["snapshot_days"]
                    else listed(state, plain, True),
                )

    def test_what_goes_is_said_before_it_goes(self) -> None:
        with self.state() as state:
            before, seen = there(state), []

            class Said(io.StringIO):
                def write(self, words: str) -> int:
                    seen.append(there(state) == before)
                    return super().write(words)

            said = Said()
            with contextlib.redirect_stderr(said):
                run_gc(F.parser().parse_args(["gc", "--yes", "--keep", "28"]))
            self.assertTrue(seen and all(seen))
            self.assertEqual(
                said.getvalue(),
                "frostline gc: removing records (2 run): 2, app copies no phone needs: 1, half-made snapshots of saved data: 1, "
                "raw frames whose recorder was killed: 1, private copies of folders whose call is gone: 1\n",
            )
            self.assertEqual(
                self.gc(["--yes", "--keep", "28"])[1], "", "nothing is left to go"
            )


if __name__ == "__main__":
    unittest.main()
