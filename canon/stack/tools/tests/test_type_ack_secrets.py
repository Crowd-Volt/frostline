"""hid-typing review of #1376: no plaintext of a secure field or a flow secret reaches a type or eraseText result, error or
step failure. The observer reports a secure input as "<secure: N chars>"; acknowledgement works on that length."""

import argparse
import unittest
from collections.abc import Callable, Sequence
from unittest import mock

import frostline_type_ack as ACK
import frostline_type_secret as TS
from tests.test_type_content_check import F

PASSWORD = "hunter2pass"
PHONE = "2050123456"


def fmt_phone(t: str) -> str:
    d = "".join(c for c in t if c.isdigit())[:10]
    if not d:
        return ""
    if len(d) < 4:
        return "(" + d
    if len(d) < 7:
        return "(" + d[:3] + ") " + d[3:]
    return "(" + d[:3] + ") " + d[3:6] + "-" + d[6:]


class Field:
    """an in-memory controlled field behind mocked plans, queries and tree reads, on a virtual clock"""

    def __init__(
        self,
        text: str,
        *,
        secure: bool = False,
        formatted: bool = False,
        drop_at: int | None = None,
        stuck: bool = False,
        value: str = "",
    ) -> None:
        self.text, self.secure, self.formatted, self.drop_at, self.stuck = (
            text,
            secure,
            formatted,
            drop_at,
            stuck,
        )
        self.raw, self.keys, self.t, self.verbs = value, 0, 0.0, []

    def shown(self) -> str:
        return fmt_phone(self.raw) if self.formatted else self.raw

    def send_plan(self, s: object, steps: list, **kw: object) -> tuple[int, dict]:
        self.t += 0.03
        if steps == ["BACKSPACE"]:
            if not self.stuck:
                self.raw = self.raw[:-1]
        else:
            if self.keys != self.drop_at:
                self.raw += (
                    self.text[len(self.raw)] if len(self.raw) < len(self.text) else "?"
                )
            self.keys += 1
        return self.keys, {"status": "done"}

    def text_cmd(self, s: object, verb: str, argument: str = "", **kw: object) -> dict:
        self.verbs.append(verb)
        if verb == "caret":
            return {"status": "unknown-verb"}
        v = self.shown()
        after = f"<secure: {len(v)} chars>" if self.secure else v
        return {
            "status": "ok",
            "still_first_responder": True,
            "responder": "RCTUITextField",
            "after": after,
        }

    def tree(
        self, s: object, all_nodes: bool = False, extra: str = "", forget: bool = False
    ) -> dict:
        self.verbs.append("tree" if forget else "tree-kept")
        v = "•" * len(self.shown()) if self.secure else self.shown()
        return {"nodes": [{"i": 3, "cls": "RCTUITextField", "field": True, "value": v}]}

    def sleep(self, seconds: float) -> None:
        self.t += seconds

    def now(self) -> float:
        return self.t


def patched(f: "Field | Screen") -> list:
    return [
        mock.patch.object(
            F, "live_session", lambda *a, **k: {"frames": "/nonexistent"}
        ),
        mock.patch.object(F, "send_plan", f.send_plan),
        mock.patch.object(F, "text_cmd", f.text_cmd),
        mock.patch.object(F, "get_tree", f.tree),
        mock.patch.object(F, "hosted_trees", lambda *a, **k: []),
        mock.patch.object(F, "plan_text_keys", lambda keys, gap_ms=40: ["KEY"]),
        mock.patch.object(
            F, "plan_keys", lambda keys, gap_ms=40, hold_ms=None: ["BACKSPACE"]
        ),
        mock.patch.object(F, "forget_files", lambda *a, **k: None),
        mock.patch.object(F, "frames", lambda s: "/nonexistent"),
        mock.patch.object(
            F, "_classify_focused_field_secure", lambda *a, **k: "unknown"
        ),
        mock.patch.object(F.time, "sleep", f.sleep),
        mock.patch.object(F.time, "monotonic", f.now),
    ]


def run_type(f: Field, *, secret: bool) -> dict:
    ns = argparse.Namespace(
        text=None if secret else f.text,
        via=None,
        secret=secret,
        verify=not secret,
        check=True,
        responder_hint="RCTUITextField" if secret else None,
        paced_check=secret,
    )
    ps = patched(f)
    for p in ps:
        p.start()
    try:
        return F._type_text(ns, secret_text=f.text if secret else None)
    finally:
        for p in reversed(ps):
            p.stop()
        TS.FORGET_READS[0] = False


class SecureField(unittest.TestCase):
    def test_typed_without_secret_is_acknowledged_by_length_and_hidden(self) -> None:
        f = Field(PASSWORD, secure=True)
        out = run_type(f, secret=False)
        self.assertTrue(out["ok"], out)
        self.assertEqual((out["compare"], out["field_secure"]), ("length", True))
        self.assertNotIn(PASSWORD, repr(out))
        self.assertNotIn("got", out)

    def test_a_key_written_over_in_a_secure_field_is_sent_again(self) -> None:
        out = run_type(Field(PASSWORD, secure=True, drop_at=3), secret=False)
        self.assertTrue(out["ok"], out)
        self.assertGreaterEqual(out["repairs"], 1)
        self.assertNotIn(PASSWORD[:5], repr(out))

    def test_a_secure_field_that_never_echoes_fails_without_plaintext(self) -> None:
        class Dead(Field):
            def send_plan(
                self, s: object, steps: list, **kw: object
            ) -> tuple[int, dict]:
                self.t += 0.03
                return 1, {"status": "done"}

        out = run_type(Dead(PASSWORD, secure=True), secret=False)
        self.assertFalse(out["ok"])
        self.assertNotIn(PASSWORD, repr(out))

    def test_typed_as_a_secret_reads_the_tree_never_the_text(self) -> None:
        f = Field(PASSWORD, secure=True)
        out = run_type(f, secret=True)
        self.assertTrue(out["ok"], out)
        self.assertNotIn(PASSWORD, repr(out))
        self.assertFalse(set(f.verbs) - {"tree", "caret"}, f.verbs)


class FirstEchoWait(unittest.TestCase):
    """typing-8dev r2: a starved device's late first insertion is waited for, typed or secret, and nothing is typed twice"""

    class Late(Field):
        def __init__(
            self, text: str, late: float | None, *, formatted: bool = False
        ) -> None:
            super().__init__(text, formatted=formatted)
            self.late, self.pending = late, None

        def send_plan(self, s: object, steps: list, **kw: object) -> tuple[int, dict]:
            if self.keys == 0 and steps != ["BACKSPACE"]:
                self.t += 0.03
                self.keys += 1
                self.pending = None if self.late is None else self.t + self.late
                return self.keys, {"status": "done"}
            return super().send_plan(s, steps, **kw)

        def shown(self) -> str:
            if self.pending is not None and self.t >= self.pending:
                self.raw, self.pending = self.text[0] + self.raw, None
            return super().shown()

    def run_late(
        self, late: float | None, *, secret: bool, wait_share: float
    ) -> tuple[dict, "Field"]:
        f = self.Late(PHONE, late, formatted=True)
        extra = [
            mock.patch.object(F, "app_pid", lambda s: 4242),
            mock.patch.object(
                F, "_main_thread_wait", lambda pid: (0, int(f.t * wait_share * 1e9))
            ),
        ]
        for p in extra:
            p.start()
        try:
            return run_type(f, secret=secret), f
        finally:
            for p in reversed(extra):
                p.stop()

    def test_a_late_first_insertion_is_waited_for_typed_and_secret(self) -> None:
        for secret in (False, True):
            out, f = self.run_late(6.5, secret=secret, wait_share=0.5)
            with self.subTest(secret=secret):
                self.assertTrue(out["ok"], out)
                self.assertEqual((f.shown(), f.keys), (fmt_phone(PHONE), len(PHONE)))
                self.assertGreaterEqual(out["first_key_wait_ms"], 6500)
                self.assertNotIn(
                    PHONE,
                    repr(
                        {
                            k: v
                            for k, v in out.items()
                            if k not in ("text", "got", "field")
                        }
                    )
                    if not secret
                    else repr(out),
                )

    def test_an_idle_device_fails_in_the_normal_window_typed_and_secret(self) -> None:
        for secret in (False, True):
            out, f = self.run_late(6.5, secret=secret, wait_share=0.0)
            with self.subTest(secret=secret):
                self.assertFalse(out["ok"])
                self.assertNotIn("first_key_wait_ms", out)
                self.assertEqual(f.keys, 1)

    def test_a_key_that_never_shows_fails_at_the_cap(self) -> None:
        for secret in (False, True):
            out, f = self.run_late(None, secret=secret, wait_share=0.5)
            with self.subTest(secret=secret):
                self.assertFalse(out["ok"])
                self.assertGreaterEqual(out["first_key_wait_ms"], 12000)
                self.assertEqual(f.keys, 1)


class FormattedSecret(unittest.TestCase):
    def test_a_lost_digit_of_a_flow_secret_fails_with_lengths_only(self) -> None:
        class Overwritten(Field):
            def send_plan(
                self, s: object, steps: list, **kw: object
            ) -> tuple[int, dict]:
                n, r = super().send_plan(s, steps, **kw)
                if len(self.raw) == 5:  # every 5th digit is written over by the app
                    self.raw = self.raw[:4]
                return n, r

        out = run_type(Overwritten(PHONE, formatted=True), secret=True)
        self.assertFalse(out["ok"])
        for leak in (PHONE, "(205", "205) 0", "2050"):
            self.assertNotIn(leak, repr(out))

    def test_erase_after_a_secret_queries_nothing_and_shows_lengths(self) -> None:
        f = Field(PHONE, formatted=True, stuck=True, value=PHONE[:7])
        ps = patched(f)
        for p in ps:
            p.start()
        TS.FORGET_READS[0] = True
        try:
            with self.assertRaises(F.StepFailed) as cm:
                F._flow_step(
                    {"frames": "/x"},
                    {"cmd": "eraseText", "arg": 20},
                    "/x",
                    {"_field_cls": "RCTUITextField"},
                )
        finally:
            TS.FORGET_READS[0] = False
            for p in reversed(ps):
                p.stop()
        self.assertNotIn("(205", str(cm.exception))
        self.assertNotIn("2050", str(cm.exception))
        self.assertIn("characters", str(cm.exception))
        self.assertFalse(set(f.verbs) - {"tree", "caret"}, f.verbs)

    def test_erase_of_a_secure_controlled_field_empties_it(self) -> None:
        f = Field(PASSWORD, secure=True, value=PASSWORD)
        ps = patched(f)
        for p in ps:
            p.start()
        try:
            out = F._flow_step(
                {"frames": "/x"}, {"cmd": "eraseText", "arg": 20}, "/x", {}
            )
        finally:
            for p in reversed(ps):
                p.stop()
        self.assertEqual((f.raw, out["erased"]), ("", len(PASSWORD)))
        self.assertNotIn(PASSWORD, repr(out))


class Screen:
    """several inputs of one class (Email + Password, or the probe's Phone/Plain/Free); keys go to the focused one. An older
    observer (empty_key False) reports an empty input's placeholder (its label) as its value; a newer one says "empty"."""

    def __init__(
        self,
        values: list[str],
        focused: int,
        secure: frozenset[int] = frozenset(),
        caps: tuple = (),
        labels: Sequence[str | None] | None = None,
        empty_key: bool = False,
        text: str = "",
    ) -> None:
        self.values, self.focused, self.secure, self.caps = (
            list(values),
            focused,
            set(secure),
            caps,
        )
        self.labels: list[str | None] = (
            list(labels) if labels else [f"Field {i}" for i in range(len(values))]
        )
        self.empty_key, self.text = empty_key, text
        self.t, self.verbs, self.lose_focus = 0.0, [], False
        self.after_backspace: Callable[[Screen], None] | None = None

    def send_plan(self, s: object, steps: list, **kw: object) -> tuple[int, dict]:
        self.t += 0.03
        v = self.values[self.focused]
        if steps == ["BACKSPACE"]:
            self.values[self.focused] = v[:-1]
            if self.after_backspace is not None:
                self.after_backspace(self)
        elif len(v) < len(self.text):
            self.values[self.focused] = v + self.text[len(v)]
        return 1, {"status": "done"}

    def text_cmd(self, s: object, verb: str, argument: str = "", **kw: object) -> dict:
        self.verbs.append(verb)
        if verb == "caret":
            return {"status": "unknown-verb"}
        if self.lose_focus:
            return {"status": "ok", "still_first_responder": False}
        v = self.values[self.focused]
        after = f"<secure: {len(v)} chars>" if self.focused in self.secure else v
        return {
            "status": "ok",
            "still_first_responder": True,
            "responder": "RCTUITextField",
            "after": after,
        }

    def tree(
        self, s: object, all_nodes: bool = False, extra: str = "", forget: bool = False
    ) -> dict:
        self.verbs.append("tree" if forget else "tree-kept")
        nodes = []
        for i, v in enumerate(self.values):
            n = {
                "i": 10 + i,
                "cls": "RCTUITextField",
                "field": True,
                "label": self.labels[i],
                "value": "\u2022" * len(v)
                if i in self.secure
                else (v or self.labels[i]),
            }  # empty: the placeholder
            if self.empty_key:
                n["empty"] = not v
            nodes.append(n)
        caps = list(self.caps) + (["empty"] if self.empty_key else [])
        return {"nodes": nodes, "caps": caps}

    def sleep(self, seconds: float) -> None:
        self.t += seconds

    def now(self) -> float:
        return self.t


def erase_on(screen: Screen, *, forget: bool, remembered: object = None) -> dict:
    ps = patched(screen)
    for p in ps:
        p.start()
    TS.FORGET_READS[0], TS.LAST_FIELD[0] = forget, remembered
    try:
        return F._flow_step(
            {"frames": "/x"},
            {"cmd": "eraseText", "arg": 30},
            "/x",
            {"_field_cls": "RCTUITextField"},
        )
    finally:
        TS.FORGET_READS[0], TS.LAST_FIELD[0] = False, None
        for p in reversed(ps):
            p.stop()


class EraseAmongSeveralFields(unittest.TestCase):
    def test_a_secure_password_beside_an_email_is_erased_by_query(self) -> None:
        screen = Screen(["me@example.com", PASSWORD], focused=1, secure=frozenset({1}))
        out = erase_on(screen, forget=False)
        self.assertEqual(screen.values, ["me@example.com", ""])
        self.assertEqual(out["erased"], len(PASSWORD))
        self.assertNotIn(PASSWORD, repr(out))

    def test_after_a_secret_the_remembered_field_is_erased(self) -> None:
        for values, focused in (
            ([PHONE, "me@example.com"], 0),
            (["", fmt_phone(PHONE), "free"], 1),
        ):
            with self.subTest(fields=len(values)):
                screen = Screen(values, focused=focused)
                out = erase_on(screen, forget=True, remembered=("a", 10 + focused))
                self.assertEqual(screen.values[focused], "")
                self.assertEqual(
                    [v for i, v in enumerate(screen.values) if i != focused],
                    [v for i, v in enumerate(values) if i != focused],
                )
                self.assertNotIn("2050", repr(out))
                self.assertFalse(set(screen.verbs) - {"tree"}, screen.verbs)

    def test_after_a_secret_with_no_remembered_field_a_backspace_finds_it(self) -> None:
        for values, focused in (
            ([PHONE, "me@example.com"], 0),
            (["", fmt_phone(PHONE), "free"], 1),
        ):
            with self.subTest(fields=len(values)):
                screen = Screen(values, focused=focused)
                out = erase_on(screen, forget=True)
                self.assertEqual(screen.values[focused], "")
                self.assertEqual(out["erased"], len(values[focused]))
                self.assertNotIn("2050", repr(out))
                self.assertFalse(set(screen.verbs) - {"tree"}, screen.verbs)

    def test_an_unreadable_field_is_never_a_success(self) -> None:
        screen = Screen([PASSWORD], focused=0, secure=frozenset({0}))

        def lose(s: object, verb: str, argument: str = "", **kw: object) -> dict:
            screen.lose_focus = len(screen.verbs) > 3
            return Screen.text_cmd(screen, s, verb, argument, **kw)

        screen.text_cmd = lose  # type: ignore[method-assign]
        with self.assertRaises(F.StepFailed) as cm:
            erase_on(screen, forget=False)
        self.assertNotIn(PASSWORD, str(cm.exception))


class FailClosed(unittest.TestCase):
    def test_the_observer_secure_report_is_secure(self) -> None:
        with mock.patch.object(
            F, "get_tree", side_effect=AssertionError("no tree needed")
        ):
            self.assertIs(
                F._classify_focused_field_secure(
                    {}, focus={"after": "<secure: 4 chars>"}
                ),
                True,
            )
            self.assertIs(
                F._classify_focused_field_secure(
                    {}, focus={"field_text": "<secure: 0 chars>"}
                ),
                True,
            )

    def test_focus_lost_before_typing_never_echoes_the_text(self) -> None:
        class Gone(Field):
            def text_cmd(
                self, s: object, verb: str, argument: str = "", **kw: object
            ) -> dict:
                r = super().text_cmd(s, verb, argument, **kw)
                if (
                    len(self.verbs) > 1
                ):  # the first query found the focus; then it is gone
                    return {"status": "ok", "still_first_responder": False}
                return r

        out = run_type(Gone(PASSWORD, secure=True), secret=False)
        self.assertFalse(out["ok"])
        self.assertNotIn(PASSWORD, repr(out))


class CaretGate(unittest.TestCase):
    def test_no_caret_verb_to_an_observer_that_did_not_offer_it(self) -> None:
        for caps, sent in (((), False), (("caret",), True)):
            screen = Screen([PHONE], focused=0, caps=caps)
            ps = patched(screen)
            for p in ps:
                p.start()
            try:
                reader = F._AckTree({}, PHONE, "RCTUITextField")
                reader.start()
                F._AckPorts({}, [], reader, True).caret_end()
            finally:
                for p in reversed(ps):
                    p.stop()
            self.assertEqual("caret" in screen.verbs, sent, caps)


class EmptyInput(unittest.TestCase):
    def test_only_the_observer_says_empty(self) -> None:
        self.assertEqual(
            F._input_value({"value": "Phone", "label": "Phone", "empty": True}), ""
        )
        self.assertEqual(
            F._input_value({"value": "Phone", "label": "Phone", "empty": False}),
            "Phone",
        )
        self.assertEqual(
            F._input_value({"value": "Phone", "label": "Phone"}), "Phone"
        )  # older observer: unknown, kept

    def test_erase_text_equal_to_the_label(self) -> None:
        # A: "Phone" in a field labelled "Phone"; C: "Phone1" (stops at "Phone" on the way); both observer shapes
        for value in ("Phone", "Phone1"):
            for empty_key in (False, True):
                for values, focused in (
                    ([value], 0),
                    (["", value], 1),
                ):  # B: another, empty input beside it
                    with self.subTest(
                        value=value, empty_key=empty_key, fields=len(values)
                    ):
                        labels = ["Email", "Phone"][-len(values) :]
                        screen = Screen(
                            values, focused=focused, labels=labels, empty_key=empty_key
                        )
                        out = erase_on(screen, forget=True)
                        self.assertEqual(screen.values[focused], "")
                        self.assertEqual(out["erased"], len(value))

    def test_an_empty_field_on_an_older_observer_is_empty_after_a_backspace_changes_nothing(
        self,
    ) -> None:
        screen = Screen([""], focused=0, labels=["Phone"])
        out = erase_on(screen, forget=True)
        self.assertEqual((out["erased"], screen.values), (0, [""]))

    def test_type_text_equal_to_the_label(self) -> None:
        # D: a secret "Phone" typed into an empty field labelled "Phone" (older observer: before reads "Phone")
        for empty_key in (False, True):
            with self.subTest(empty_key=empty_key):
                screen = Screen(
                    [""], focused=0, labels=["Phone"], empty_key=empty_key, text="Phone"
                )
                ps = patched(screen)
                for p in ps:
                    p.start()
                try:
                    ns = argparse.Namespace(
                        text=None,
                        via=None,
                        secret=True,
                        verify=False,
                        check=True,
                        responder_hint="RCTUITextField",
                        paced_check=True,
                    )
                    out = F._type_text(ns, secret_text="Phone")
                finally:
                    TS.FORGET_READS[0] = False
                    for p in reversed(ps):
                        p.stop()
                self.assertTrue(out["ok"], out)
                self.assertEqual(screen.values, ["Phone"])


class PositiveObservationOnly(unittest.TestCase):
    """erase and type succeed only on a positive observation of the final state; anything unknown fails"""

    def test_focus_lost_after_a_transient_empty_read_fails(self) -> None:
        reads = iter(["x", "", None, None, None, None, None, None] + [None] * 400)

        class Ports:
            t = 0.0

            def key(self, index: int) -> bool:
                return True

            def backspace(self) -> bool:
                return True

            def caret_end(self) -> bool:
                return False

            def read(self) -> str | None:
                return next(reads)

            def now(self) -> float:
                return self.t

            def sleep(self, seconds: float) -> None:
                self.t += seconds

        er = ACK.erase(Ports(), 5)
        self.assertEqual((er.reason, er.value), ("unreadable", None))

    def test_any_erase_reason_is_a_step_failure(self) -> None:
        screen = Screen(["abc"], focused=0, labels=["Name"])
        with mock.patch.object(
            ACK, "erase", lambda *a, **k: ACK.Erased(1, "", 1, "unstable")
        ):
            with self.assertRaises(F.StepFailed):
                erase_on(screen, forget=False)

    def test_chaos_erase_succeeds_only_when_it_saw_it(self) -> None:
        import random  # noqa: PLC0415

        from test_type_ack import Chaos  # noqa: PLC0415

        for seed in range(300):
            er = ACK.erase(Chaos(random.Random(seed)), 4)
            if not er.reason:
                self.assertTrue(er.value == "" or er.deleted == 4, (seed, er))


class FocusMoves(unittest.TestCase):
    def test_a_focus_moving_step_forgets_the_field(self) -> None:
        for cmd in (
            "tapOn",
            "longPressOn",
            "launchApp",
            "stopApp",
            "openLink",
            "back",
            "pressKey",
            "swipe",
        ):
            TS.LAST_FIELD[0] = ("a", 10)
            with self.subTest(cmd=cmd), self.assertRaises(F.StepFailed):
                F._flow_step({}, {"cmd": cmd, "arg": {}}, "/x", {"launch_failed": True})
            self.assertIsNone(TS.LAST_FIELD[0])
        TS.LAST_FIELD[0] = ("a", 10)
        with self.assertRaises(F.StepFailed):
            F._flow_step(
                {}, {"cmd": "eraseText", "arg": 1}, "/x", {"launch_failed": True}
            )
        self.assertEqual(TS.LAST_FIELD[0], ("a", 10))
        TS.LAST_FIELD[0] = None

    def test_erase_a_then_tap_b_then_erase_b(self) -> None:
        screen = Screen([PHONE, "me@example.com"], focused=0, labels=["Phone", "Email"])
        erase_on(screen, forget=True, remembered=("a", 10))
        self.assertEqual(screen.values, ["", "me@example.com"])
        TS.LAST_FIELD[0] = ("a", 10)
        with self.assertRaises(
            F.StepFailed
        ):  # the tap itself is not run here; its step forgets the field
            F._flow_step(
                {}, {"cmd": "tapOn", "arg": "Email"}, "/x", {"launch_failed": True}
            )
        screen.focused = 1
        out = erase_on(screen, forget=True, remembered=TS.LAST_FIELD[0])
        self.assertEqual(screen.values, ["", ""])
        self.assertEqual(out["erased"], len("me@example.com"))

    def test_the_probe_says_when_it_cannot_tell(self) -> None:
        screen = Screen(["abc", "def"], focused=0, labels=["A", "B"])
        screen.send_plan = lambda s, steps, **kw: (1, {"status": "done"})  # type: ignore[method-assign]
        with self.assertRaises(F.StepFailed) as cm:
            erase_on(screen, forget=True)
        self.assertIn(
            "could not tell which of 2 inputs has focus (one backspace sent)",
            str(cm.exception),
        )


class FinalReview(unittest.TestCase):
    """the last three silent-success holes of the #1376 review, each reproduced"""

    def test_a_banner_mounting_above_the_field_does_not_read_as_empty(self) -> None:
        def banner(
            screen: Screen,
        ) -> None:  # an input mounts above: every node index shifts once
            if screen.labels[0] != "Banner":
                screen.values.insert(0, "")
                screen.labels.insert(0, "Banner")
                screen.focused += 1

        for empty_key in (False, True):
            with self.subTest(empty_key=empty_key):
                screen = Screen(
                    [PHONE], focused=0, labels=["Phone"], empty_key=empty_key
                )
                screen.after_backspace = banner
                out = erase_on(screen, forget=True, remembered=("a", 10))
                self.assertEqual(screen.values[screen.focused], "")
                self.assertEqual(out["erased"], len(PHONE))

    def test_a_field_that_cannot_be_found_again_fails(self) -> None:
        def twin(
            screen: Screen,
        ) -> None:  # the field is gone and two look-alikes stand where it was
            if len(screen.values) == 1:
                screen.values[:] = ["", "x", "y"]
                screen.labels[:] = ["Banner", "Phone", "Phone"]
                screen.focused = 1

        screen = Screen([PHONE], focused=0, labels=["Phone"], empty_key=True)
        screen.after_backspace = twin
        with self.assertRaises(F.StepFailed):
            erase_on(screen, forget=True, remembered=("a", 10))

    def test_no_inputs_on_the_screen_fails(self) -> None:
        for empty_key in (False, True):
            with self.subTest(empty_key=empty_key), self.assertRaises(F.StepFailed):
                erase_on(
                    Screen([], focused=0, labels=[], empty_key=empty_key), forget=True
                )

    def test_a_backspace_the_app_reverts_is_not_a_deletion(self) -> None:
        class Reverting:
            t, value = 0.0, "Phone"

            def key(self, index: int) -> bool:
                return True

            def backspace(self) -> bool:
                self.value = "Phon"  # shows, then the app writes "Phone" back
                self.revert_at = self.t + 0.1
                return True

            def caret_end(self) -> bool:
                return False

            def read(self) -> str | None:
                if self.value == "Phon" and self.t >= self.revert_at:
                    self.value = "Phone"
                return self.value

            def now(self) -> float:
                return self.t

            def sleep(self, seconds: float) -> None:
                self.t += seconds

        er = ACK.erase(Reverting(), 5, placeholder=lambda v: v == "Phone")
        self.assertTrue(er.reason, er)
        self.assertEqual(er.value, "Phone")

    def test_no_label_is_never_the_text_none(self) -> None:
        screen = Screen(["None"], focused=0, labels=[None])
        screen.send_plan = lambda s, steps, **kw: (1, {"status": "done"})  # type: ignore[method-assign]
        with self.assertRaises(F.StepFailed):
            erase_on(screen, forget=True)


if __name__ == "__main__":
    unittest.main()
