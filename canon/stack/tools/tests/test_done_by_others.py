"""A phone takes commands while it runs a test: `frostline test` says which ones somebody else gave it, so a person who reads a red
test knows. The rows are the run's own record of calls, agent-calls.jsonl."""

import ast
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parents[1]))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="others-"))
import frostline_test as ft  # noqa: E402

NOON = 1798027200.0  # 2026-12-23 12:00:00 UTC


def row(at: float, argv: str, **result: object) -> str:
    return json.dumps({"t": NOON + at, "argv": argv.split(), "result": result})


class DoneByOthers(unittest.TestCase):
    def said(self, *lines: str) -> tuple[list[dict[str, Any]], str]:
        with tempfile.TemporaryDirectory() as run:
            (Path(run) / "agent-calls.jsonl").write_text(
                "".join(x + "\n" for x in lines)
            )
            rows = ft.done_by_others(run)
        return rows, ft.others_note(rows)

    def test_a_tap_from_outside_is_told(self) -> None:
        rows, note = self.said(
            row(1, "tap Outside", cmd="tap", ok=True, injector="done"),
            row(6, "type hunter2", cmd="type", ok=True, injector="done"),
            row(7, "tap Outside", cmd="tap", ok=True, injector="done"),
        )
        self.assertEqual(
            rows,
            [
                {"t": "2026-12-23T12:00:01Z", "command": "tap"},
                {"t": "2026-12-23T12:00:06Z", "command": "type"},
                {"t": "2026-12-23T12:00:07Z", "command": "tap"},
            ],
        )
        self.assertIn(
            "somebody else used this phone: 2 x tap, 1 x type, since 12:00:01 UTC", note
        )
        self.assertNotIn("hunter2", json.dumps(rows) + note)

    def test_an_input_that_failed_after_it_was_sent_is_told(self) -> None:
        for more in (
            {"error": "expect-failed", "injector": "done"},
            {"error": "outcome-unknown"},
            {"error": "timeout"},
            {"error": "device-failed"},
        ):
            with self.subTest(more):
                rows, _ = self.said(row(0, "tap Buy", cmd="tap", ok=False, **more))
                self.assertEqual([x["command"] for x in rows], ["tap"])

    def test_the_runs_own_calls_and_reading_ones_are_not(self) -> None:
        """the first rows are what a run on a phone wrote, in its order"""
        self.assertEqual(
            self.said(
                row(0, "tap Outside", cmd="tap", ok=False, error="no-session"),
                row(1, "look", cmd="look", ok=True),
                row(2, "live", cmd="live", ok=True, frames=40, inputs=0),
                row(3, "device release", cmd="device release", ok=True),
                row(4, "state list", cmd="state list", ok=True),
                row(70, "down --timeout=300", cmd="down", ok=True).replace(
                    '"--timeout=300"', json.dumps("--why=" + ft.OWN_DOWN)
                ),
                row(0, "_test-step run", cmd="_test-step", ok=True),
                row(0, "test xctest", cmd="test", ok=False, error="test-failed"),
                row(71, "_cache-kick --after-down", ok=True),
            ),
            ([], ""),
        )

    def test_a_command_that_reads_or_changes_is_told_only_when_it_changed(self) -> None:
        for argv, told, more in (
            ("device camera status", False, {}),
            ("device camera off", True, {}),
            ("device motion status", False, {}),
            ("device motion rest", True, {}),
            ("device bluetooth status", False, {}),
            ("device bluetooth off", True, {}),
            ("device keyboard list", False, {}),
            ("device keyboard add de_DE", True, {}),
            ("device conditions", False, {}),
            ("device conditions list --deadline=9", False, {}),
            ("device conditions off", True, {}),
            ("device conditions --port=8080", True, {}),
            ("device accessibility --deadline=9", False, {}),
            ("device accessibility --contrast=on", True, {}),
            ("device clipboard", False, {"types": ["public.text"], "text_bytes": 3}),
            ("device clipboard", True, {"set": True, "bytes": 3}),
            ("device spawn list", True, {}),
            ("gc --yes", False, {}),
        ):
            with self.subTest(argv, told=told):
                words = argv.split()
                verb = words[0] if words[0] == "gc" else " ".join(words[:2])
                rows, _ = self.said(row(1, argv, cmd=verb, ok=True, **more))
                self.assertEqual([x["command"] for x in rows], [verb] if told else [])
        rows, _ = self.said(row(1, "tap status", cmd="tap", ok=True))
        self.assertEqual(len(rows), 1)  # a label, not a word of the command

    def test_a_record_that_went_on_in_a_second_file_is_read_whole(self) -> None:
        first = row(1, "device home", cmd="device home", ok=True) + "\n"
        then = row(2, "tap Buy", cmd="tap", ok=True, injector="done") + "\n"
        with tempfile.TemporaryDirectory() as run:
            (Path(run) / "agent-calls.jsonl.1").write_text(first + then)
            (Path(run) / "agent-calls.jsonl").write_text(
                first + row(900, "tap Pay", cmd="tap", ok=True) + "\n"
            )
            rows = ft.done_by_others(run)
        self.assertEqual(
            [(x["t"][11:-1], x["command"]) for x in rows],
            [("12:00:01", "device home"), ("12:00:02", "tap"), ("12:15:00", "tap")],
        )

    def test_a_phone_used_by_hand_on_a_page_is_told(self) -> None:
        """MEASURED 12-23: the page takes hold of the phone before its first touch; its `live` call ends after the summary is made"""
        hold = "device hold --seconds=60 --owner=x"
        rows, note = self.said(
            row(3, hold, cmd="device hold", ok=False, error="busy"),
            row(5, hold, cmd="device hold", ok=True),
            row(9, "tap Buy", cmd="tap", ok=True),
            row(35, hold, cmd="device hold", ok=True),
        )
        self.assertEqual([x["command"] for x in rows], ["device hold", "tap"])
        self.assertIn(
            "used this phone: by hand on a page that shows it, 1 x tap, since 12:00:05 UTC",
            note,
        )

    def test_a_pages_own_call_says_how_many_inputs_came(self) -> None:
        rows, note = self.said(
            row(5, "device hold", cmd="device hold", ok=True),
            row(2, "live", cmd="live", ok=False, frames=40, inputs=3),
        )
        self.assertEqual(
            rows[1], {"t": "2026-12-23T12:00:02Z", "command": "live", "inputs": 3}
        )
        self.assertIn("3 inputs on such a page, since 12:00:02 UTC", note)

    def test_somebody_elses_down_is_told(self) -> None:
        rows, _ = self.said(row(9, "down --wait", cmd="down", ok=True))
        self.assertEqual([x["command"] for x in rows], ["down"])

    def test_a_record_that_cannot_be_read_is_no_error(self) -> None:
        self.assertEqual(ft.done_by_others(None), [])
        self.assertEqual(ft.done_by_others("/nonexistent"), [])
        broken = (
            "",
            "{",
            "[]",
            '{"t":1}',
            '{"t":"x","argv":["tap"],"result":{}}',
            '{"t":1,"argv":[],"result":{}}',
            '{"t":1,"argv":["tap"],"result":[]}',
        )
        self.assertEqual(self.said(*broken), ([], ""))

    def test_the_summary_has_both_remarks_of_every_run(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            runs = [Path(root) / "a", Path(root) / "a-r1"]
            for i, run in enumerate(runs):
                run.mkdir()
                (run / "agent-calls.jsonl").write_text(
                    row(i * 60, "tap Buy", cmd="tap", ok=True) + "\n"
                )
            dirs = [str(runs[0]), None, str(runs[1])]
            got = ft.remarks({"note": "a line was added"}, 3, False, dirs)
        self.assertEqual(
            [x["t"] for x in got["done_by_others"]],
            ["2026-12-23T12:00:00Z", "2026-12-23T12:01:00Z"],
        )
        self.assertRegex(
            got["note"], r"^a line was added\. While the tests ran, .*2 x tap"
        )
        self.assertEqual(
            ft.remarks({}, 3, False, []), {"done_by_others": [], "note": ""}
        )

    def test_a_phone_started_by_others_meanwhile_is_not_the_tests_own(self) -> None:
        mine = {"id": "test-1", "run": "/runs/a", "state": "ended"}
        self.assertEqual(ft.run_of(mine, "test-1"), "/runs/a")
        self.assertIsNone(ft.run_of({"id": "up-2", "run": "/runs/b"}, "test-1"))
        self.assertIsNone(ft.run_of(None, "test-1"))

    def test_the_command_hands_over_all_that_the_remarks_need(self) -> None:
        """read, not run: the test command needs a phone"""
        text = ast.unparse(
            ast.parse((TOOLS / "frostline_commands/lifecycle.py").read_text())
        )
        self.assertIn("run_dirs.append(ft.run_of(host.read_session(), iname))", text)
        self.assertIn(
            "**ft.remarks(cfg, summary['run'], summary['started_twice'], run_dirs)",
            text,
        )

    def test_the_words_are_the_commands_own(self) -> None:
        """a reading command with a new name would be told as a change; the run's own `down` by a new reason too"""
        table = json.loads((TOOLS / "verbs.json").read_text())["operations"]
        self.assertEqual(sorted(ft.READS - set(table) - {"uitree", "wait"}), [])
        reading = {
            (name, word)
            for name, op in table.items()
            for arg in op.get("args") or ()
            for word in set(arg.get("choices") or ()) & {"status", "list"}
            if " " in name
        }
        said = {(name, word) for name, words in ft.READ_WORDS.items() for word in words}
        self.assertEqual(sorted(reading - said), [])
        self.assertEqual(sorted(set(ft.READ_WORDS) - set(table)), [])
        tree = ast.parse((TOOLS / "frostline_commands/lifecycle.py").read_text())
        self.assertIn(
            ft.OWN_DOWN,
            [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)],
        )


if __name__ == "__main__":
    unittest.main()
