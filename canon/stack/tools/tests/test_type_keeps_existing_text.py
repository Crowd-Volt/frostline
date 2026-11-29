"""input-bugfix: the typed-field check never erases text this `type` did not put in the field.

MEASURED (W2-tap r12, lab 4, stock 4.38.6, Settings search): the field read "ab" with the caret between the letters and
`type x` answered ok:false and left "b", 5 of 5 (with --no-check: "axb", 5 of 5). The check expected an append, called
"axb" doubled keys and sent 5 backspaces from the caret."""

import argparse
import importlib
import itertools
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests.test_type_content_check import F

KEY = ("a", 1)
DOT = F.SECURE_DOT
ACK = importlib.import_module("frostline_type_ack")  # on the path once F is loaded


class Field:
    """one text input with a caret (or a selection); each backspace plan acts at the caret, as UIKit's does"""

    def __init__(
        self,
        text: str,
        start: int | None = None,
        end: int | None = None,
        secure: bool = False,
    ) -> None:
        self.text, self.secure = text, secure
        self.start = len(text) if start is None else start
        self.end = self.start if end is None else end
        self.backspaces = 0

    def values(self, *_a: object, **_k: object) -> dict[tuple[str, int], str]:
        return {KEY: DOT * len(self.text) if self.secure else self.text}

    def insert(self, s: str) -> None:
        self.text = self.text[: self.start] + s + self.text[self.end :]
        self.start = self.end = self.start + len(s)

    def send(
        self, _s: object, plan: tuple[str, Any], **_k: object
    ) -> tuple[int, dict[str, str]]:
        kind, what = plan
        if kind == "type":
            self.insert(what)
        else:
            self.backspaces += what
            for _ in range(what):
                if self.start == self.end and self.start:
                    self.start -= 1
                self.text = self.text[: self.start] + self.text[self.end :]
                self.end = self.start
        return 1, {"status": "done"}


def run(
    field: Field,
    text: str,
    arrives: str | None = None,
    secret: bool = False,
    selection: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """type TEXT (ARRIVES: what the first try delivered, when keys were lost or doubled), then the check; a retype is exact"""
    before = field.values()
    field.insert(text if arrives is None else arrives)
    clock = itertools.count()
    with (
        tempfile.TemporaryDirectory() as d,
        mock.patch.object(F, "TYPE_SETTLE", False),
        mock.patch.object(F, "TYPE_HASH", False),
        mock.patch.object(F, "SECRET_RETYPES", 2),
        mock.patch.object(F.time, "sleep"),
        mock.patch.object(F.time, "time", side_effect=lambda: next(clock)),
        mock.patch.object(F, "field_values", side_effect=field.values),
        mock.patch.object(F, "frames", return_value=Path(d)),
        mock.patch.object(F, "forget_files"),
        mock.patch.object(
            F, "plan_text_keys", side_effect=lambda keys, **k: ("type", text)
        ),
        mock.patch.object(
            F, "plan_keys", side_effect=lambda keys, **k: ("backspace", len(keys))
        ),
        mock.patch.object(F, "send_plan", side_effect=field.send),
    ):
        return F.secret_check(
            {}, text, [0] * len(text), before, secret=secret, selection=selection
        )


class Check(unittest.TestCase):
    def test_a_selection_the_text_extends_is_not_retyped(self) -> None:
        """REVIEW-1773 S2: "Price: 10", 10 selected, 100 typed read as two lost keys and became "Price: 10100"."""
        for text, start, end, typed in (
            ("Price: 10", 7, 9, "100"),
            ("hello wor", 6, 9, "world"),
            ("abc", 2, 3, "cd"),
        ):
            want = text[:start] + typed + text[end:]
            for selection, check in (
                ((end - start, len(text)), "ok"),
                (None, "unverified"),
            ):
                with self.subTest(text=text, selection=selection):
                    field = Field(text, start, end)
                    r = run(field, typed, selection=selection)
                    self.assertEqual((field.text, field.backspaces), (want, 0))
                    self.assertTrue(r["check"].startswith(check), r)
        field = Field("Price: 10")  # no selection: the same reading is lost keys
        r = run(field, "100", arrives="0", selection=(0, 9))
        self.assertEqual(
            (field.text, r["check"]), ("Price: 10100", "ok after 1 retype")
        )

    def test_a_plan_not_reported_done_is_never_sent_again(self) -> None:
        """REVIEW-1773 S3: on an unchanged field the plan was sent again 0.5 s later, and late keys were typed twice."""
        sent: list[object] = []

        def send(_s: object, plan: object, **_k: object) -> tuple[int, dict[str, str]]:
            sent.append(plan)
            return 1, {"status": "aborted"}

        with (
            mock.patch.object(F, "live_session", return_value={}),
            mock.patch.object(
                F,
                "text_cmd",
                return_value={"status": "ok", "still_first_responder": 1},
            ),
            mock.patch.object(F, "_classify_focused_field_secure", return_value=False),
            mock.patch.object(F, "field_values", return_value={KEY: "xy"}),
            mock.patch.object(F, "type_echo_enabled", return_value=False),
            mock.patch.object(F, "_selection_before", return_value=None),
            mock.patch.object(F, "send_plan", side_effect=send),
            mock.patch.object(F.time, "sleep"),
        ):
            r = F.cmd_type(
                argparse.Namespace(
                    text="ab", via=None, secret=False, verify=False, check=True
                )
            )
        self.assertEqual(len(sent), 1, r)
        self.assertEqual((r["ok"], r["injector"]), (False, "aborted"))
        self.assertTrue(r["check"].startswith("unverified: outcome unknown"), r)

    def test_r12_caret_between_the_letters(self) -> None:
        field = Field("ab", 1)
        r = run(field, "x")
        self.assertEqual((field.text, field.backspaces), ("axb", 0))
        self.assertEqual((r["check"], r["compare"]), ("ok", "insertion"))

    def test_caret_at_the_start_and_at_the_end(self) -> None:
        for start, want in ((0, "xyab"), (2, "abxy")):
            with self.subTest(start=start):
                field = Field("ab", start)
                self.assertEqual(run(field, "xy")["check"], "ok")
                self.assertEqual((field.text, field.backspaces), (want, 0))

    def test_a_selection_replaced_by_the_keys(self) -> None:
        field = Field("hello", 1, 4)
        r = run(field, "ipp")
        self.assertEqual((field.text, field.backspaces, r["check"]), ("hippo", 0, "ok"))
        field = Field("hello", 1, 4)
        r = run(field, "x")
        self.assertEqual(
            (field.text, field.backspaces, r["compare"]), ("hxo", 0, "insertion")
        )

    def test_lost_or_doubled_keys_inside_the_text_erase_nothing(self) -> None:
        for text, got, after in (("hello", "hllo", "ahllob"), ("x", "xx", "axxb")):
            with self.subTest(got=got):
                field = Field("ab", 1)
                r = run(field, text, arrives=got)
                self.assertEqual((field.text, field.backspaces), (after, 0))
                self.assertTrue(r["check"].startswith("unverified"), r)
                self.assertNotIn("ok", r)

    def test_lost_keys_at_the_end_are_retyped_and_only_they_are_deleted(self) -> None:
        field = Field("old ")
        r = run(field, "appear", arrives="aper")
        self.assertEqual(
            (field.text, field.backspaces, r["check"]),
            ("old appear", 4, "ok after 1 retype"),
        )

    def test_an_empty_field_is_retyped_with_no_extra_backspace(self) -> None:
        for secure in (False, True):
            with self.subTest(secure=secure):
                field = Field("", secure=secure)
                r = run(field, "appear", arrives="aper", secret=secure)
                self.assertEqual((field.text, field.backspaces), ("appear", 4))
                self.assertTrue(r["check"].startswith("ok after 1 retype"), r)

    def test_a_secure_field_with_text_is_never_erased(self) -> None:
        for start in (1, 4):
            with self.subTest(start=start):
                field = Field("pass", start, secure=True)
                r = run(field, "word", arrives="wrd", secret=True)
                self.assertEqual((len(field.text), field.backspaces), (7, 0))
                self.assertTrue(r["check"].startswith("unverified"), r)
        field = Field("pass", 2, secure=True)
        r = run(field, "word", secret=True)
        self.assertEqual(
            (field.text, field.backspaces, r["compare"]), ("pawordss", 0, "length")
        )

    def test_emoji_beside_the_caret(self) -> None:
        field = Field("a\U0001f680b", 2)
        r = run(field, "x")
        self.assertEqual(
            (field.text, field.backspaces, r["check"]), ("a\U0001f680xb", 0, "ok")
        )
        self.assertTrue(F._inserted("ab", "a\U0001f680b", "\U0001f680"))

    def test_a_field_not_seen_before_is_never_erased(self) -> None:
        field = Field("keep me")
        with mock.patch.object(
            field,
            "values",
            side_effect=itertools.chain([{}], itertools.repeat({KEY: "keep mexx"})),
        ):
            r = run(field, "x")
        self.assertEqual(field.backspaces, 0)
        self.assertTrue(r["check"].startswith("unverified"), r)


class Reads(unittest.TestCase):
    def test_an_empty_input_reads_empty_not_as_its_placeholder(self) -> None:
        nodes = [
            {"i": 1, "field": True, "empty": True, "value": "Search"},
            {"i": 2, "field": True, "web": True},
            {"i": 3, "value": ""},
            {"i": 4, "field": True, "empty": False, "value": "ab"},
        ]
        with mock.patch.object(F, "get_tree", return_value={"nodes": nodes}):
            self.assertEqual(
                F.field_values({}), {("a", 1): "", ("a", 2): "", ("a", 4): "ab"}
            )

    def test_an_input_that_stayed_empty_or_appeared_empty_did_not_change(self) -> None:
        self.assertEqual(
            F._arrived({KEY: ""}, {KEY: "", ("a", 2): ""}, "x"), (None, None)
        )

    def test_an_unchanged_echo_never_acknowledges_the_next_key(self) -> None:
        self.assertNotEqual(F._arrived({KEY: "hello"}, {KEY: "hxllo"}, "xl")[1], "ok")


class Paced(unittest.TestCase):
    """the acknowledged-key path (controlled fields): a backspace is sent only for characters newer than the field's text"""

    def test_a_mid_field_insert_counts_as_progress(self) -> None:
        self.assertEqual(ACK.split("ab", "axb", "xy"), (1, 0))
        self.assertEqual(ACK.split("ab", "axyb", "xy"), (2, 0))
        self.assertEqual(ACK.split("ab", "xab", "x"), (1, 0))

    def test_one_key_over_a_selection_is_ok_and_gets_no_backspace(self) -> None:
        for after, want in (("helz", True), ("hzzz", False)):
            reader = mock.Mock(before="hello", saw_secure=False, field=None)
            reader.start.return_value = "hello"
            state = ACK.State(
                n=1, value=after, changed_t=0.0, sent_t=0.0, reason="changed"
            )
            res = ACK.Outcome(False, state, after)
            with (
                self.subTest(after=after),
                mock.patch.object(
                    F.TS, "FORGET_READS", [False]
                ),  # a secret's test before this one leaves it set
                mock.patch.object(F, "_AckQuery", return_value=reader),
                mock.patch.object(F, "_AckPorts", return_value=mock.Mock(sent=1)),
                mock.patch.object(ACK, "run", return_value=res),
            ):
                out = F.ack_type({}, "z", [0], secret=False)
                self.assertEqual(out["ok"], want, out)

    def test_a_mid_field_insert_is_named_so(self) -> None:
        self.assertEqual(ACK.compare_kind("ab", "axb", "x"), "insertion")

    def test_what_cannot_be_proved_new_gets_no_backspace(self) -> None:
        for value in ("axxb", "azb", "b", "hxo"):
            with self.subTest(value=value):
                self.assertIsNone(ACK.split("ab", value, "x"))
                _, act = ACK.decide(
                    ACK.start(1, 0.0, "ab")[0], ACK.split("ab", value, "x"), 1.0
                )
                self.assertIs(act, ACK.Act.STOP)


if __name__ == "__main__":
    unittest.main()
