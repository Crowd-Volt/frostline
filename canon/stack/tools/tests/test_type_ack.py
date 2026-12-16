"""hid-typing: acknowledged typing into a controlled field (frostline_type_ack), against an in-memory React Native field.

The fake field models what lab 2 measured (2026-11-23): a hardware key is accepted by UIKit and inserted a moment later; the
app's JavaScript writes the formatted value back after its own round trip, and only when its event count is still current
(RCTTextInputComponentView); a key accepted but not yet inserted when that write lands is applied inside it and lost."""

import random
import sys
import unittest
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_type_ack as ACK  # noqa: E402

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


@dataclass
class FakeRNField:
    """virtual clock; keys: (accepted_t, inserted_t, char or None for a backspace); JS writes: (t, count, text)"""

    key_delay: tuple[float, float] = (0.03, 0.1)
    js_delay: tuple[float, float] = (0.05, 0.3)
    format: bool = True
    seed: int = 0
    text: str = ""
    count: int = 0
    now_t: float = 0.0
    keys: list[tuple[float, float, str | None]] = field(default_factory=list)
    writes: list[tuple[float, int, str]] = field(default_factory=list)
    lost: int = 0
    caret: int = 0  # insertion point
    misplace_once: bool = False  # the first write that lands puts the caret after the first character (MEASURED "(02")
    caret_ok: bool = True  # the observer can move the caret (single-line, left-to-right, a kit with the verb)
    rng: random.Random = field(init=False)

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed)

    def _advance(self, t: float) -> None:
        while True:
            key = min(
                (k for k in self.keys if k[1] <= t), key=lambda k: k[1], default=None
            )
            write = min(
                (w for w in self.writes if w[0] <= t), key=lambda w: w[0], default=None
            )
            if write is not None and (key is None or write[0] <= key[1]):
                self.writes.remove(write)
                when, count, value = write
                if count == self.count and value != self.text:
                    # the write lands: a key UIKit accepted but has not inserted yet is applied inside it and lost
                    for k in [k for k in self.keys if k[0] <= when < k[1]]:
                        self.keys.remove(k)
                        self.lost += 1
                    # the caret keeps its distance from the end, as the text input component does
                    self.caret = max(0, len(value) - (len(self.text) - self.caret))
                    if self.misplace_once:
                        self.caret, self.misplace_once = min(1, len(value)), False
                    self.text = value
                continue
            if key is None:
                break
            self.keys.remove(key)
            when, ch = key[1], key[2]
            if ch is None:
                if self.caret:
                    self.text = self.text[: self.caret - 1] + self.text[self.caret :]
                    self.caret -= 1
            else:
                self.text = self.text[: self.caret] + ch + self.text[self.caret :]
                self.caret += 1
            self.count += 1
            out = fmt_phone(self.text) if self.format else self.text
            self.writes.append(
                (when + self.rng.uniform(*self.js_delay), self.count, out)
            )
        self.now_t = t

    def press(self, ch: str | None) -> None:
        self.keys.append(
            (self.now_t, self.now_t + self.rng.uniform(*self.key_delay), ch)
        )

    def value(self) -> str:
        self._advance(self.now_t)
        return self.text

    def wait(self, s: float) -> None:
        self._advance(self.now_t + s)


class Ports:
    def __init__(self, f: FakeRNField, text: str, read_s: float = 0.008) -> None:
        self.f, self.text, self.read_s, self.sent = f, text, read_s, []

    def key(self, index: int) -> bool:
        self.sent.append(self.text[index])
        self.f.wait(0.03)  # the injector's plan
        self.f.press(self.text[index])
        return True

    def backspace(self) -> bool:
        self.sent.append(None)
        self.f.wait(0.03)
        self.f.press(None)
        return True

    def caret_end(self) -> bool:
        self.f.value()
        if self.f.caret_ok:
            self.f.caret = len(self.f.text)
        return self.f.caret_ok

    def read(self) -> str | None:
        self.f.wait(self.read_s)
        return self.f.value()

    def now(self) -> float:
        return self.f.now_t

    def sleep(self, seconds: float) -> None:
        self.f.wait(seconds)


def fixed_gap(f: FakeRNField, text: str, gap: float) -> str:
    for ch in text:
        f.press(ch)
        f.wait(gap)
    f.wait(2.0)
    return f.value()


class Progress(unittest.TestCase):
    def test_plain_append(self) -> None:
        self.assertEqual(ACK.progress("ab", "ab12", "123"), 2)
        self.assertEqual(ACK.progress("", "", "123"), 0)
        self.assertIsNone(ACK.progress("", "13", "123"))

    def test_formatted_letters_and_digits(self) -> None:
        self.assertEqual(ACK.progress("", "(2", PHONE), 1)
        self.assertEqual(ACK.progress("", "(205) 012-3", PHONE), 7)
        self.assertIsNone(ACK.progress("", "(250", PHONE))  # a lost 0
        self.assertIsNone(
            ACK.progress("", "(205) 012:3", PHONE)
        )  # not a formatting character

    def test_typed_punctuation_is_never_formatting(self) -> None:
        self.assertIsNone(ACK.progress("", "a b", "a-b"))
        self.assertEqual(ACK.progress("", "a-", "a-b"), 2)

    def test_secure_counts_bullets(self) -> None:
        dot = ACK.SECURE_DOT
        self.assertEqual(ACK.progress("", dot * 3, "abcd"), 3)
        self.assertEqual(ACK.progress("Password", dot * 2, "abcd"), 2)
        self.assertIsNone(ACK.progress("", dot * 5, "abcd"))


class Split(unittest.TestCase):
    def test_wrong_characters_after_the_text_are_extra(self) -> None:
        self.assertEqual(ACK.split("", "(22", PHONE), (1, 1))  # the 2 arrived twice
        self.assertEqual(ACK.split("", "(205) 0", PHONE), (4, 0))
        self.assertEqual(ACK.split("", "abx", "abc"), (2, 1))
        self.assertEqual(ACK.split("", ACK.SECURE_DOT * 5, "abcd"), (4, 1))
        self.assertIsNone(ACK.split("", "(205) 0:", PHONE))


def settled(
    st: ACK.State, t: float, value: str, shown: tuple[int, int] | None
) -> tuple[ACK.State, ACK.Act]:
    st, act = ACK.step(st, ACK.Read(t, value, shown))
    return ACK.step(st, ACK.Read(t + st.still_s + 1e-3, value, shown))


class Machine(unittest.TestCase):
    def test_a_key_shown_and_still_moves_on(self) -> None:
        st, act = ACK.start(2, 0.0)
        self.assertIs(act, ACK.Act.KEY)
        st, act = ACK.sent(st, 0.0, True)
        st, act = ACK.step(st, ACK.Read(0.05, "1", (1, 0)))
        self.assertIs(st.phase, ACK.Phase.AWAIT_STILL)
        st, act = ACK.step(st, ACK.Read(0.05 + st.still_s, "1", (1, 0)))
        self.assertEqual((st.k, act), (1, ACK.Act.KEY))

    def test_a_reformat_after_the_echo_widens_the_window(self) -> None:
        st, _ = ACK.sent(ACK.start(3, 0.0)[0], 0.0, True)
        st, _ = ACK.step(st, ACK.Read(0.05, "2", (1, 0)))
        st, _ = ACK.step(st, ACK.Read(0.45, "(2", (1, 0)))
        self.assertGreaterEqual(st.still_s, 1.5 * 0.4)
        self.assertIs(st.phase, ACK.Phase.AWAIT_STILL)

    def test_a_key_written_over_is_sent_again(self) -> None:
        st, _ = ACK.sent(ACK.start(3, 0.0)[0], 0.0, True)
        st, act = settled(st, 0.05, "2", (1, 0))
        self.assertEqual((act, st.k), (ACK.Act.KEY, 1))
        st, _ = ACK.sent(st, 0.3, True)
        st, _ = ACK.step(
            st, ACK.Read(0.5, "(2", (1, 0))
        )  # the late reformat; the 0 is gone inside it
        self.assertGreaterEqual(st.still_s, 1.5 * (0.5 - 0.05))
        st, act = ACK.step(st, ACK.Read(0.5 + st.still_s + 1e-3, "(2", (1, 0)))
        self.assertEqual((act, st.k, st.total_repairs), (ACK.Act.KEY, 1, 1))

    def test_a_blind_reader_never_resends(self) -> None:
        st, _ = ACK.sent(ACK.start(3, 0.0)[0], 0.0, True)
        st, act = ACK.step(st, ACK.Read(ACK.ECHO_FIRST_S + 0.1, "", (0, 0)))
        self.assertEqual(
            (act, st.phase, st.reason), (ACK.Act.STOP, ACK.Phase.FAILED, "unobserved")
        )

    def test_a_key_that_arrived_twice_is_deleted(self) -> None:
        st, _ = ACK.sent(ACK.start(3, 0.0)[0], 0.0, True)
        st, _ = settled(st, 0.05, "(2", (1, 0))
        st, _ = ACK.sent(st, 1.0, True)
        st, act = settled(st, 1.1, "(22", (1, 1))
        self.assertIs(act, ACK.Act.BACKSPACE)

    def test_decisions_that_gain_nothing_are_bounded(self) -> None:
        st = ACK.State(n=3, base="(2", best=1, stuck=ACK.MAX_REPAIRS)
        st, act = ACK.decide(st, (1, 0), 0.0)
        self.assertEqual(
            (act, st.phase, st.reason), (ACK.Act.STOP, ACK.Phase.FAILED, "lost")
        )

    def test_something_else_in_the_field_fails(self) -> None:
        st, _ = ACK.sent(ACK.start(3, 0.0)[0], 0.0, True)
        st, act = settled(st, 0.1, "xyz", None)
        self.assertEqual((st.phase, st.reason), (ACK.Phase.FAILED, "changed"))

    def test_done_only_when_the_whole_text_shows(self) -> None:
        st = ACK.State(n=2, base="1", best=1)
        st, act = ACK.decide(st, (2, 0), 0.0)
        self.assertEqual((act, st.phase), (ACK.Act.STOP, ACK.Phase.DONE))


class AgainstTheFakeField(unittest.TestCase):
    def test_the_fake_field_loses_keys_at_a_fixed_gap(self) -> None:
        # the model reproduces the measurement: a fixed 120 ms gap into a 100-300 ms round trip loses digits
        lost = sum(
            fixed_gap(FakeRNField(js_delay=(0.1, 0.3), seed=s), PHONE, 0.12)
            != fmt_phone(PHONE)
            for s in range(20)
        )
        self.assertGreater(lost, 5)

    def test_acknowledged_typing_is_exact(self) -> None:
        for seed in range(150):
            rng = random.Random(seed)
            js = (rng.uniform(0.0, 0.15), rng.uniform(0.15, 0.6))
            key = (0.01, rng.uniform(0.02, 0.4))
            f = FakeRNField(key_delay=key, js_delay=js, seed=seed)
            ports = Ports(f, PHONE)
            out = ACK.run(ports, "", PHONE)
            with self.subTest(seed=seed, js=js, key=key, reason=out.state.reason):
                f.wait(2.0)
                self.assertTrue(out.ok)
                self.assertEqual(f.value(), fmt_phone(PHONE))
                self.assertEqual(ACK.compare_kind("", f.value(), PHONE), "formatted")

    def test_never_ok_with_the_wrong_value(self) -> None:
        # harsh: keys can sit in UIKit's queue longer than the app's round trip; any answer may fail, but an ok is exact
        oks = 0
        for seed in range(150):
            rng = random.Random(1000 + seed)
            f = FakeRNField(
                key_delay=(0.01, rng.uniform(0.2, 1.2)),
                js_delay=(0.0, rng.uniform(0.1, 1.0)),
                seed=seed,
            )
            out = ACK.run(Ports(f, PHONE), "", PHONE, budget_s=60)
            f.wait(3.0)
            if out.ok:
                oks += 1
                self.assertEqual(f.value(), fmt_phone(PHONE), seed)
            else:
                self.assertIn(
                    out.state.reason,
                    {"lost", "extra", "changed", "deadline", "unobserved"},
                )
        self.assertGreater(oks, 100)

    def test_plain_controlled_field(self) -> None:
        f = FakeRNField(format=False, js_delay=(0.1, 0.4), seed=3)
        out = ACK.run(Ports(f, "hello"), "", "hello")
        self.assertTrue(out.ok)
        self.assertEqual(ACK.compare_kind("", out.value or "", "hello"), "content")

    def test_typing_after_a_prefilled_value(self) -> None:
        f = FakeRNField(format=False, seed=4)
        f.text, f.caret = "ab", 2
        out = ACK.run(Ports(f, "cd"), "ab", "cd")
        self.assertTrue(out.ok)
        self.assertEqual(f.value(), "abcd")

    def test_erase_empties_a_reformatting_field(self) -> None:
        for seed in range(40):
            f = FakeRNField(js_delay=(0.05, 0.4), seed=seed)
            f.text = "(999) 888-7777"
            f.caret = len(f.text)
            er = ACK.erase(Ports(f, ""), 20)
            f.wait(2.0)
            with self.subTest(seed=seed):
                self.assertEqual((er.reason, f.value()), ("", ""))

    def test_erase_stops_at_count(self) -> None:
        f = FakeRNField(format=False, seed=1)
        f.text, f.caret = "abcdef", 6
        er = ACK.erase(Ports(f, ""), 2)
        self.assertEqual((er.deleted, f.value()), (2, "abcd"))


class Caret(unittest.TestCase):
    def test_a_caret_left_mid_text_is_put_back_through_the_observer(self) -> None:
        for seed in range(30):
            f = FakeRNField(js_delay=(0.05, 0.3), seed=seed, misplace_once=True)
            out = ACK.run(Ports(f, PHONE), "", PHONE)
            f.wait(3.0)
            with self.subTest(seed=seed, reason=out.state.reason):
                self.assertTrue(out.ok)
                self.assertEqual(f.value(), fmt_phone(PHONE))

    def test_no_blind_repair_where_the_caret_cannot_be_moved(self) -> None:
        # multi-line, right-to-left, or a kit without the verb: the fill fails verify instead of guessing
        failed = 0
        for seed in range(30):
            f = FakeRNField(
                js_delay=(0.05, 0.3), seed=seed, misplace_once=True, caret_ok=False
            )
            ports = Ports(f, PHONE)
            out = ACK.run(ports, "", PHONE)
            if not out.ok:
                failed += 1
                self.assertIn(out.state.reason, {"caret", "extra", "lost"})
            else:
                f.wait(3.0)
                self.assertEqual(f.value(), fmt_phone(PHONE))
        self.assertGreater(failed, 0)

    def test_a_suffix_after_the_text_is_not_repaired(self) -> None:
        # "50%": a character the user did not type after the caret
        st, _ = ACK.sent(ACK.start(2, 0.0)[0], 0.0, True)
        st, act = settled(st, 0.1, "5%", ACK.split("", "5%", "50"))
        self.assertEqual((act, st.reason), (ACK.Act.STOP, "changed"))


CHAOS_VALUES = [
    "",
    "2",
    "(2",
    "(20",
    "x",
    "(02",
    "(22",
    "20501",
    None,
    ACK.SECURE_DOT * 3,
    "2050123456",
]


class Chaos:
    """a field that does anything: random values, unreadable reads, keys that land or not, a caret that moves or not"""

    def __init__(self, rng: random.Random) -> None:
        self.rng, self.t, self.last = rng, 0.0, ""

    def key(self, index: int) -> bool:
        self.t += 0.03
        return self.rng.random() < 0.9

    def backspace(self) -> bool:
        self.t += 0.03
        return True

    def caret_end(self) -> bool:
        return self.rng.random() < 0.5

    def read(self) -> str | None:
        self.t += self.rng.choice((0.001, 0.008, 0.2))
        if self.rng.random() < 0.3:
            self.last = self.rng.choice(CHAOS_VALUES)
        return self.last

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


class SlowReads:
    """a field on a script: send N (key or backspace) schedules SCRIPT[N] as (seconds after the send, value); read M after the
    first change (0 = the read that saw it) takes SLOW[M] seconds, every other read READ_S"""

    def __init__(
        self, value: str, script: dict, slow: dict, read_s: float = 0.01
    ) -> None:
        self.t, self.value, self.script, self.slow, self.read_s = (
            0.0,
            value,
            script,
            slow,
            read_s,
        )
        self.events: list[tuple[float, str]] = []
        self.sent = 0
        self.after: int | None = None
        self.last = value

    def _send(self) -> bool:
        self.t += 0.03
        self.events += [(self.t + dt, v) for dt, v in self.script.get(self.sent, [])]
        self.sent += 1
        self.after = None
        return True

    def key(self, index: int) -> bool:
        return self._send()

    def backspace(self) -> bool:
        return self._send()

    def caret_end(self) -> bool:
        return False

    def read(self) -> str | None:
        self.t += (
            self.slow.get(self.after, self.read_s)
            if self.after is not None
            else self.read_s
        )
        for when, v in sorted(self.events):
            if when <= self.t:
                self.value = v
        self.events = [e for e in self.events if e[0] > self.t]
        if self.value != self.last and self.after is None:
            self.after = 0
        if self.after is not None:
            self.after += 1
        self.last = self.value
        return self.value

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


class LateFirstField:
    """a field whose first key's text shows LATE s after it was sent (None: never); later keys 0.1 s. Every read takes READ_S.
    STARVED (a callable of the clock, or None) is Ports.starved."""

    def __init__(
        self,
        text: str,
        late: float | None,
        read_s: float,
        starved: Callable[[float], bool] | None = None,
    ) -> None:
        self.text, self.late, self.read_s, self.t, self.sent = (
            text,
            late,
            read_s,
            0.0,
            0,
        )
        self.due: list[tuple[float, str]] = []
        self.value = ""
        if starved is not None:
            self.starved = lambda: starved(self.t)

    def key(self, index: int) -> bool:
        self.t += 0.03
        delay = self.late if self.sent == 0 else 0.1
        if delay is not None:
            self.due.append((self.t + delay, self.text[: index + 1]))
        self.sent += 1
        return True

    def backspace(self) -> bool:
        raise AssertionError("nothing to delete")

    def caret_end(self) -> bool:
        return False

    def read(self) -> str | None:
        self.t += self.read_s
        for when, v in sorted(self.due):
            if when <= self.t:
                self.value = v
        return self.value

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


class FirstEchoWait(unittest.TestCase):
    """typing-8dev r2: the platform inserted a delivered first key's text 4.5-6.5 s late on a starved device; wait, never resend"""

    def test_a_late_insertion_on_a_starved_device_passes_with_no_duplicate(
        self,
    ) -> None:
        f = LateFirstField("20", 6.5, read_s=0.4)  # reads of 0.4 s: starved
        out = ACK.run(f, "", "20")
        self.assertEqual((out.ok, out.value, f.sent), (True, "20", 2))
        self.assertTrue(out.state.first_wait_extended)
        self.assertGreaterEqual(out.state.first_wait_s, 6.5)
        self.assertLess(out.state.first_wait_s, 7.5)

    def test_a_key_that_never_shows_fails_at_the_cap(self) -> None:
        f = LateFirstField("20", None, read_s=0.4)
        out = ACK.run(f, "", "20")
        self.assertEqual((out.ok, out.state.reason, f.sent), (False, "unobserved", 1))
        self.assertGreaterEqual(out.state.first_wait_s, ACK.FIRST_ECHO_CAP_S)
        self.assertLess(f.t, ACK.FIRST_ECHO_CAP_S + 1.0)

    def test_an_unloaded_device_keeps_the_normal_window(self) -> None:
        f = LateFirstField("20", 6.5, read_s=0.01)
        out = ACK.run(f, "", "20")
        self.assertEqual(
            (out.ok, out.state.reason, out.state.first_wait_extended),
            (False, "unobserved", False),
        )
        self.assertLess(f.t, ACK.ECHO_FIRST_S + 0.5)

    def test_the_app_cpu_signal_alone_counts_as_starved(self) -> None:
        f = LateFirstField("20", 6.5, read_s=0.01, starved=lambda t: True)
        out = ACK.run(f, "", "20")
        self.assertEqual(
            (out.ok, f.sent, out.state.first_wait_extended), (True, 2, True)
        )

    def test_the_wait_ends_when_the_starvation_does(self) -> None:
        f = LateFirstField("20", None, read_s=0.01, starved=lambda t: t < 7.0)
        out = ACK.run(f, "", "20")
        self.assertEqual(out.state.reason, "unobserved")
        self.assertLess(f.t, 7.5)

    def test_step_waits_only_while_starved(self) -> None:
        st, _ = ACK.sent(ACK.start(3, 0.0)[0], 0.0, True)
        st, act = ACK.step(
            st, ACK.Read(ACK.ECHO_FIRST_S + 0.1, "", (0, 0), starved=True)
        )
        self.assertEqual((act, st.first_wait_extended), (ACK.Act.READ, True))
        st, act = ACK.step(
            st, ACK.Read(ACK.ECHO_FIRST_S + 0.5, "", (0, 0), starved=False)
        )
        self.assertEqual((act, st.reason), (ACK.Act.STOP, "unobserved"))

    def test_only_the_first_key_is_waited_for(self) -> None:
        st = ACK.State(
            n=3,
            k=1,
            phase=ACK.Phase.AWAIT_CHANGE,
            seen_change=True,
            last=ACK.Act.KEY,
            echo_s=1.0,
            value="2",
        )
        st, act = ACK.step(st, ACK.Read(2.0, "2", (1, 0), starved=True))
        self.assertIsNot(
            act, ACK.Act.READ
        )  # a later key decides as before (resent from the settled value)
        self.assertFalse(st.first_wait_extended)


class Bounds(unittest.TestCase):
    def test_backspace_echo_teaches_nothing(self) -> None:
        st, _ = ACK.sent(ACK.start(3, 0.0)[0], 0.0, True, ACK.Act.KEY)
        st, _ = settled(st, 0.05, "(2", (1, 0))
        st, _ = ACK.sent(st, 0.4, True, ACK.Act.KEY)
        st, act = settled(st, 0.5, "(22", (1, 1))
        self.assertIs(act, ACK.Act.BACKSPACE)
        still, seen = st.still_s, st.echo_seen_s
        st, _ = ACK.sent(st, 2.0, True, ACK.Act.BACKSPACE)
        st, _ = ACK.step(
            st, ACK.Read(2.9, "(2", (1, 0))
        )  # the backspace shows 0.9 s later
        st, _ = ACK.step(st, ACK.Read(3.5, "(2", (1, 0)))
        self.assertEqual((st.still_s, st.echo_seen_s), (still, seen))

    def test_a_field_that_never_settles_fails_unstable(self) -> None:
        st, _ = ACK.sent(ACK.start(3, 0.0)[0], 0.0, True)
        t, n = 0.05, 0
        while st.phase is not ACK.Phase.FAILED:
            n += 1
            st, _ = ACK.step(st, ACK.Read(t, "2" if n % 2 else "(2", (1, 0)))
            t += 0.05
        self.assertEqual(st.reason, "unstable")
        self.assertLessEqual(t, 0.05 + ACK.UNSTABLE_S + 0.1)

    def test_one_slow_reformat_is_not_unstable(self) -> None:
        # typing-8dev (canary, 8 devices, 2 of 4 runs): the first key showed "2" 1.036 s after it was sent and "(2" was seen
        # over 2 s later; the field then held the right value, but the learned still window (2.5 s) ran past UNSTABLE_S
        # and the fill failed "unstable" after one key. Only a change that late is unstable; a quiet field gets its window.
        echo = 1.036
        st, _ = ACK.sent(ACK.start(10, 0.0)[0], 0.0, True)
        st, _ = ACK.step(st, ACK.Read(echo, "2", (1, 0)))
        st, _ = ACK.step(st, ACK.Read(echo + 2.1, "(2", (1, 0)))
        self.assertEqual(st.still_s, ACK.STILL_CAP_S)
        t, act = echo + 2.1, ACK.Act.READ
        while act is ACK.Act.READ:
            t += 0.05
            st, act = ACK.step(st, ACK.Read(t, "(2", (1, 0)))
        self.assertEqual(
            (act, st.phase, st.k, st.reason), (ACK.Act.KEY, ACK.Phase.SEND, 1, "")
        )
        self.assertGreater(
            t - echo, ACK.UNSTABLE_S
        )  # the window this used to cut short
        self.assertLessEqual(t - echo, ACK.UNSTABLE_S + ACK.STILL_CAP_S + 0.1)

    def test_a_change_after_unstable_s_still_fails(self) -> None:
        st, _ = ACK.sent(ACK.start(3, 0.0)[0], 0.0, True)
        st, _ = ACK.step(st, ACK.Read(0.1, "2", (1, 0)))
        st, act = ACK.step(st, ACK.Read(0.1 + ACK.UNSTABLE_S, "(2", (1, 0)))
        self.assertEqual((act, st.reason), (ACK.Act.STOP, "unstable"))

    def test_a_slow_read_after_the_echo_types_exactly(self) -> None:
        # MEASURED (typing-8dev, lab 6, 8 devices): the echo "2" seen 0.48 s after the key, then the next read took 3.9 s and
        # returned "(2"; a 2.5 s window was learned and the fill failed "unstable" at 5.0 s on a quiet, correct field
        for slow in (
            2.1,
            3.93,
            ACK.UNSTABLE_S + 0.3,
        ):  # the last read returns after UNSTABLE_S but was asked before it
            f = SlowReads(
                "", {0: [(0.45, "2"), (0.6, "(2")], 1: [(0.1, "(20")]}, slow={1: slow}
            )
            out = ACK.run(f, "", "20")
            with self.subTest(slow=slow):
                self.assertEqual(
                    (out.ok, out.state.reason, out.value, f.sent), (True, "", "(20", 2)
                )
                # the slow read was asked for right after the echo: its latency is not learned as the app's (N3)
                self.assertLess(out.state.still_s, ACK.STILL_CAP_S)

    def test_a_read_past_the_budget_decides_nothing(self) -> None:
        # review of #1501, F1: one read after the echo that returns a quiet, correct value past the budget must not pass
        f = SlowReads("", {0: [(0.45, "2")]}, slow={1: 60.0})
        out = ACK.run(f, "", "2")
        self.assertEqual((out.ok, out.state.reason), (False, "deadline"))
        self.assertGreater(f.t, ACK.budget(1, ACK.READ_SLACK_CAP_S))

    def test_an_erase_read_past_the_budget_decides_nothing(self) -> None:
        f = SlowReads("ab", {0: [(0.1, "a")]}, slow={1: 60.0})
        er = ACK.erase(f, 1)
        self.assertEqual(er.reason, "deadline")

    def test_the_budget_grows_with_slow_reads_within_a_cap(self) -> None:
        self.assertAlmostEqual(ACK.budget(1, 3.9), ACK.budget(1) + 7.8)
        self.assertEqual(
            ACK.budget(2, 1e6), ACK.budget(2) + 2 * 2 * ACK.READ_SLACK_CAP_S
        )

    def test_every_read_slow_still_completes_with_a_repair(self) -> None:
        # every read 3.9 s; the first key is written over after its echo and sent again (review of #1501, N2: it hit the old
        # 14.5 s budget)
        f = SlowReads(
            "", {0: [(0.3, "2"), (4.5, "")], 1: [(0.3, "2")]}, slow={}, read_s=3.9
        )
        out = ACK.run(f, "", "2")
        self.assertEqual(
            (out.ok, out.value, f.sent, out.state.total_repairs), (True, "2", 2, 1)
        )
        self.assertGreater(f.t, ACK.budget(1))

    def test_a_late_duplicate_seen_by_a_slow_read_is_repaired(self) -> None:
        f = SlowReads(
            "",
            {0: [(0.45, "2"), (2.0, "22")], 1: [(0.1, "2")], 2: [(0.1, "20")]},
            slow={1: 3.9},
        )
        out = ACK.run(f, "", "20")
        self.assertEqual((out.ok, out.value), (True, "20"))
        self.assertGreaterEqual(out.state.total_repairs, 1)

    def test_one_slow_moment_does_not_pin_the_still_window(self) -> None:
        # review of #1501, N3: the window learned from one slow change decays at each new key
        st, _ = ACK.sent(ACK.start(3, 0.0)[0], 0.0, True)
        st, _ = ACK.step(st, ACK.Read(0.1, "2", (1, 0)))
        st, _ = ACK.step(st, ACK.Read(2.2, "(2", (1, 0)))
        self.assertEqual(st.still_s, ACK.STILL_CAP_S)
        st, act = ACK.step(st, ACK.Read(2.2 + st.still_s + 0.01, "(2", (1, 0)))
        self.assertIs(act, ACK.Act.KEY)
        st, _ = ACK.sent(st, 5.0, True)
        self.assertEqual(st.still_s, ACK.STILL_CAP_S * ACK.STILL_DECAY)

    def test_the_reader_latency_is_not_learned_as_the_app_latency(self) -> None:
        st, _ = ACK.sent(ACK.start(3, 0.0)[0], 0.0, True)
        st, _ = ACK.step(st, ACK.Read(0.1, "2", (1, 0)))
        st, _ = ACK.step(
            st, ACK.Read(4.0, "(2", (1, 0), 0.12)
        )  # asked right after the echo, returned 3.9 s later
        self.assertLess(st.still_s, 0.5)

    def test_a_read_states_when_it_was_asked_for(self) -> None:
        self.assertEqual(ACK.Read(3.0, "", (0, 0)).issued, 3.0)
        self.assertEqual(ACK.Read(3.0, "", (0, 0), 1.0).issued, 1.0)

    def test_a_change_seen_by_a_read_asked_late_still_fails(self) -> None:
        st, _ = ACK.sent(ACK.start(3, 0.0)[0], 0.0, True)
        st, _ = ACK.step(st, ACK.Read(0.1, "2", (1, 0)))
        st, act = ACK.step(
            st, ACK.Read(0.1 + ACK.UNSTABLE_S + 0.2, "(2", (1, 0), 0.1 + ACK.UNSTABLE_S)
        )
        self.assertEqual((act, st.reason), (ACK.Act.STOP, "unstable"))

    def test_erase_waits_out_a_slow_read(self) -> None:
        for slow in (2.1, ACK.UNSTABLE_S + 0.3):
            f = SlowReads(
                "(999) 8", {0: [(0.1, "(999) "), (0.2, "(999)")]}, slow={1: slow}
            )
            er = ACK.erase(f, 1)
            with self.subTest(slow=slow):
                self.assertEqual((er.reason, er.deleted, er.value), ("", 1, "(999)"))

    def test_a_field_that_cannot_be_read_fails_fast(self) -> None:
        st, _ = ACK.sent(ACK.start(3, 0.0)[0], 0.0, True)
        st, _ = ACK.step(st, ACK.Read(0.1, None, None))
        st, act = ACK.step(st, ACK.Read(0.1 + ACK.UNREADABLE_S, None, None))
        self.assertEqual((act, st.reason), (ACK.Act.STOP, "unreadable"))

    def test_a_field_that_takes_the_whole_text_and_leaves_is_done(self) -> None:
        # cv-switch 12-16: a code field submits on its last digit and its sheet closes before the still window ends
        st, _ = ACK.sent(ACK.start(1, 0.0)[0], 0.0, True)
        st, _ = ACK.step(st, ACK.Read(0.07, "1", (1, 0)))
        st, act = ACK.step(st, ACK.Read(0.1, None, None))
        self.assertIs(act, ACK.Act.READ)  # a moment unreadable decides nothing
        st, act = ACK.step(st, ACK.Read(0.1 + ACK.UNREADABLE_S, None, None))
        self.assertEqual(
            (act, st.phase, st.k, st.left, st.reason),
            (ACK.Act.STOP, ACK.Phase.DONE, 1, True, ""),
        )

    def test_a_field_that_leaves_short_of_the_text_still_fails(self) -> None:
        for value, shown in (("1", (1, 0)), ("11", (1, 1)), ("x", None)):
            st, _ = ACK.sent(ACK.start(2, 0.0)[0], 0.0, True)
            st, _ = ACK.step(st, ACK.Read(0.07, value, shown))
            st, _ = ACK.step(st, ACK.Read(0.1, None, None))
            st, act = ACK.step(st, ACK.Read(0.1 + ACK.UNREADABLE_S, None, None))
            with self.subTest(value=value):
                self.assertEqual(
                    (act, st.reason, st.left), (ACK.Act.STOP, "unreadable", False)
                )

    def test_a_field_back_after_a_moment_unreadable_settles_as_usual(self) -> None:
        st, _ = ACK.sent(ACK.start(1, 0.0)[0], 0.0, True)
        st, _ = ACK.step(st, ACK.Read(0.07, "1", (1, 0)))
        st, _ = ACK.step(st, ACK.Read(0.1, None, None))
        st, act = settled(st, 0.2, "1", (1, 0))
        self.assertEqual(
            (act, st.phase, st.left), (ACK.Act.STOP, ACK.Phase.DONE, False)
        )

    def test_a_code_field_that_submits_on_its_last_digit(self) -> None:
        class CodeField:
            """each key shows 30 ms after it went out; 70 ms after the last digit shows, the sheet closes"""

            def __init__(self) -> None:
                self.t, self.value, self.shown_at = 0.0, "", []

            def key(self, index: int) -> bool:
                self.shown_at.append(self.t + 0.03)
                return True

            def backspace(self) -> bool:
                raise AssertionError("nothing to repair")

            def caret_end(self) -> bool:
                return False

            def read(self) -> str | None:
                self.t += 0.008
                shown = sum(1 for at in self.shown_at if at <= self.t)
                if shown == 4 and self.t >= self.shown_at[-1] + 0.07:
                    return None
                return "1111"[:shown]

            def now(self) -> float:
                return self.t

            def sleep(self, seconds: float) -> None:
                self.t += seconds

        field = CodeField()
        out = ACK.run(field, "", "1111")
        self.assertEqual(
            (out.ok, out.value, out.state.left, len(field.shown_at)),
            (True, "1111", True, 4),
        )

    def test_echo_waits_are_capped(self) -> None:
        st, _ = ACK.sent(ACK.start(3, 0.0)[0], 0.0, True)
        st, _ = ACK.step(st, ACK.Read(4.0, "2", (1, 0)))  # a 4 s echo
        self.assertLessEqual(st.echo_s, ACK.ECHO_MAX_S)

    def test_any_field_behaviour_ends_within_the_budget(self) -> None:
        for seed in range(300):
            ports = Chaos(random.Random(seed))
            out = ACK.run(ports, "", PHONE)
            # Chaos reads take at most 0.2 s, and the budget grows with the slowest read
            self.assertLessEqual(ports.t, ACK.budget(len(PHONE), 0.2) + 1.0, seed)
            if out.ok:
                self.assertEqual(ACK.split("", out.value or "", PHONE), (len(PHONE), 0))
            ports = Chaos(random.Random(seed))
            ACK.erase(ports, 20)
            self.assertLessEqual(
                ports.t, ACK.budget(20, 0.2) + 1.0 + ACK.UNREADABLE_S, seed
            )

    def test_erase_of_a_field_that_keeps_changing_ends(self) -> None:
        class Flicker:
            t = 0.0
            n = 0

            def key(self, index: int) -> bool:
                return True

            def backspace(self) -> bool:
                return True

            def caret_end(self) -> bool:
                return False

            def read(self) -> str | None:
                self.n += 1
                return "abc" if self.n == 1 else "ab" + str(self.n % 7)

            def now(self) -> float:
                return self.t

            def sleep(self, seconds: float) -> None:
                self.t += seconds

        ports = Flicker()
        er = ACK.erase(ports, 3)
        self.assertEqual(er.reason, "unstable")
        self.assertLess(ports.t, ACK.UNSTABLE_S + ACK.ECHO_FIRST_S + 1)


class Secure(unittest.TestCase):
    def test_the_observer_report_reads_as_bullets(self) -> None:
        self.assertEqual(ACK.masked("<secure: 3 chars>"), ACK.SECURE_DOT * 3)
        self.assertEqual(ACK.masked("<secure: 0 chars>"), "")
        self.assertEqual(ACK.masked("(205"), "(205")
        self.assertEqual(
            ACK.split("", ACK.masked("<secure: 2 chars>") or "", "pass"), (2, 0)
        )

    def test_a_secure_field_is_acknowledged_by_its_length(self) -> None:
        f = FakeRNField(format=False, seed=2)

        class Masked(Ports):
            def read(self) -> str | None:
                v = super().read()
                return ACK.masked(f"<secure: {len(v or '')} chars>")

        out = ACK.run(Masked(f, "hunter22"), "", "hunter22")
        self.assertTrue(out.ok)
        self.assertEqual(f.value(), "hunter22")
        self.assertEqual(ACK.compare_kind("", out.value or "", "hunter22"), "length")


class Messages(unittest.TestCase):
    def test_a_secret_mismatch_names_lengths_only(self) -> None:
        line = ACK.mismatch("", "(205) 012-34", PHONE, secret=True, shown=8)
        self.assertNotIn("205", line)
        self.assertIn("8 characters where 10", line)

    def test_a_plain_mismatch_names_expected_and_got(self) -> None:
        line = ACK.mismatch("", "(205) 012-34", PHONE, secret=False, shown=8)
        self.assertIn(repr(PHONE), line)
        self.assertIn(repr("(205) 012-34"), line)

    def test_a_secure_field_never_shows_its_value(self) -> None:
        line = ACK.mismatch("", ACK.SECURE_DOT * 3, "pass", secret=False, shown=3)
        self.assertNotIn("pass", line.replace("passed", ""))


if __name__ == "__main__":
    unittest.main()
