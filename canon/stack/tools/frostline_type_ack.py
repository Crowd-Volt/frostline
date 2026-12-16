"""Acknowledged typing: one HID key at a time into a controlled text field, the next key only once the field shows this one and
the app has stopped changing it.

MEASURED (hid-typing lane, lab 2, 2026-11-23, kit 4.37.16, canon/valtools/typeprobe: a script-driven app with a masked phone
field): every key reached the app (its key-press handler fired 10 times for 10 digits) but 1-3 digits vanished without a
change event. A controlled text input sets the formatted value back from its script ("2" -> "(2"). A hardware key that UIKit
has accepted but not yet inserted when that write lands is applied inside it (the text input component marks the write as its
own, so the insertion counts as no change) and the new text overwrites it. The window is the app's script
round trip, so it opens with CPU contention, not with the key rate itself:
  - 1 device, 100 ms of script work per keystroke: one HID plan at 40 ms 5/5 exact, at 120 ms 0/5, at 250 ms 5/5;
  - the same keys through the observer's insertText at 0 ms (no UIKit key queue): 5/5;
  - no script cost, 4 and 8 devices typing together on 8 vCPUs: 2-4 of 12-24 fills lost digits on main (#1306).
A fixed key gap cannot fit an unknown and changing round trip. This module paces on the app's acknowledgement instead:

  decide -> SEND (a key or a backspace) -> AWAIT_CHANGE (the field changes) -> AWAIT_STILL (no change for still_s) -> decide

Every decision is made from the settled value alone: it shows text[:L] and X characters after that which are not the text.
X > 0 after the characters already confirmed (a key that was sent again arrived twice): a backspace. X > 0 with confirmed
characters disturbed (a key went in mid-text: the app's write moved the caret): the caret is put back at the end through the
observer (UITextInput selectedTextRange, single-line left-to-right inputs only), else the fill fails. Else L == len(text):
done. Else: the key text[L]; a key the app wrote over is simply still missing, so it is sent again. still_s is learned from
the app itself: a second change after a key's echo (the reformat) took that long, so the field must stay still for that long
and a half. A backspace's echo teaches nothing.

Everything is bounded: echo waits (ECHO_FIRST_S for the first key, ECHO_MAX_S after), still windows (STILL_CAP_S), a field
that never settles (a new value seen by a read asked for UNSTABLE_S or more after the echo; a field quiet by then still gets its
still window), an unreadable field (UNREADABLE_S), decisions that gain nothing (MAX_REPAIRS in a row), and
the whole fill (budget(): per character, an echo plus a still window at their caps, plus two of the slowest reads seen, capped;
a read that returns past it decides nothing; plus FIRST_ECHO_CAP_S - ECHO_FIRST_S once a late first echo is waited for). App latencies are timed by when the read that saw them was asked for, so the reader's
own latency is not learned as the app's, and each key starts from STILL_DECAY of the last still window. A reader that never sees any change
stops before a second key could arrive twice.

The rule for run() and erase(): success only on a positive observation of the expected final state (the field seen holding
the text; the field seen empty, or every requested deletion seen). Anything not observed is a failure with a reason. step() and decide() are pure; run() and erase() drive them with ports, so
tests use an in-memory field. Values never leave this module except as Outcome.value; callers decide what may be shown.
"""

from __future__ import annotations

import enum
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Protocol

FORMAT_CHARS = frozenset(" ()-+./")
SECURE_DOT = "\u2022"
STILL_S = 0.2  # first quiet window after an echo, before the app has shown how long it takes to reformat
STILL_CAP_S = 2.5  # the learned still window never exceeds this
ECHO_FIRST_S = 5.0  # the first key: no echo time measured yet (MEASURED: right after 8 devices booted together, over 1.5 s)
ECHO_MIN_S = 1.0  # later keys wait 3 measured echo times for the echo, within [ECHO_MIN_S, ECHO_MAX_S]
ECHO_MAX_S = 2.0
UNSTABLE_S = (
    STILL_CAP_S + ECHO_MAX_S
)  # a field still changing this long after an echo never settles (a change at or after it fails; quiet is never "unstable")
UNREADABLE_S = 1.0  # a field that cannot be read (focus lost) this long
MAX_REPAIRS = (
    5  # decisions in a row that gain nothing (a backspace can be written over too)
)
MAX_CARET = 2  # caret moves in one fill
STILL_DECAY = 0.75  # each new key starts from this share of the last still window (never below a steady reformat: 0.75 x (1.5 L + 0.05) > L)
# FIRST_ECHO_WAIT: a first key that shows nothing within ECHO_FIRST_S is waited for longer, up to FIRST_ECHO_CAP_S after it went
# out, only while the field is still unchanged and the device is measurably starved: one of the last STARVED_READS reads took
# STARVED_READ_S or more, or the ports say the app's main thread is waiting for a CPU (Ports.starved). MEASURED (typing-8dev r2,
# lab 6, 8 devices on 8 vCPUs, in-app probe): the key reached UIKit and the text field (pressesBegan, first responder) within
# 0.4 s and the platform's keyboard path inserted its text 4.5-6.5 s later, with the app on 0.06 core; reads there took 0.3-3.9 s,
# an idle device's about 0.05 s. Nothing is typed twice: a key that still never shows fails "unobserved".
FIRST_ECHO_CAP_S = 12.0
STARVED_READ_S = 0.25
STARVED_READS = 3
READ_SLACK_CAP_S = 4.0  # budget() adds two of the slowest reads seen per character, each at most this (MEASURED max 3.9 s, 8 devices on 8 vCPUs)
MAX_STEPS = 4000
SECURE_REPORT = re.compile(r"<secure: (\d+) chars>")


def budget(n: int, read_s: float = 0.0) -> float:
    """seconds a fill of N characters may take: every character an echo and a still window at their caps, plus two of the slowest
    reads seen so far (READ_S, each at most READ_SLACK_CAP_S): a character is seen arrive and then seen stay still, and a reader
    slowed by a starved host is not the app failing"""
    return (
        5.0
        + ECHO_FIRST_S
        + n * (ECHO_MAX_S + STILL_CAP_S + 2 * min(max(read_s, 0.0), READ_SLACK_CAP_S))
    )


def masked(value: str | None) -> str | None:
    """the observer reports a secure input as "<secure: N chars>": N bullets, so a secure field is judged by its length"""
    if value is None:
        return None
    m = SECURE_REPORT.fullmatch(value)
    return SECURE_DOT * int(m.group(1)) if m else value


def _alnum(v: str) -> str:
    return "".join(c for c in v.casefold() if c.isalnum())


def secure(v: str) -> bool:
    return bool(v) and set(v) == {SECURE_DOT}


def _common(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        n += 1
    return n


def split(before: str, value: str, text: str) -> tuple[int, int] | None:
    """(L, X): the field shows TEXT[:L] after BEFORE (what it held when typing started), then X characters that are not TEXT.
    Every one of the X is newer than BEFORE, so a backspace may delete it.

    A plain field: VALUE is BEFORE plus what was typed, or BEFORE with TEXT[:L] inserted at one place (a caret inside the
    text; X is 0). A formatting field (TEXT only letters and digits): VALUE's letters and digits are BEFORE's plus what was
    typed, and everything else in it is a formatting character. A secure field: its bullets (any bullet past len(TEXT) is
    extra). None: the value is none of these (the app changed it in another way): nothing may be deleted."""
    r = _split(before, value, text)
    if before and (r is None or r[1]) and not secure(value):
        for n in range(min(len(text), len(value) - len(before)), 0, -1):
            if len(value) == len(before) + n and any(
                value == before[:p] + text[:n] + before[p:] for p in range(len(before))
            ):
                return n, 0
    return r


def _split(before: str, value: str, text: str) -> tuple[int, int] | None:
    if secure(value):
        base = (
            len(before) if secure(before) else 0
        )  # an empty secure field shows its placeholder as its value
        m = len(value) - base
        return None if m < 0 else (min(m, len(text)), max(0, m - len(text)))
    if value.startswith(before):
        got = value[len(before) :]
        common = _common(got, text)
        if common == len(got) or not text.isalnum():
            return common, len(got) - common
    if not text.isalnum() or any(
        not c.isalnum() and c not in FORMAT_CHARS for c in value
    ):
        return None
    got, base, want = _alnum(value), _alnum(before), _alnum(text)
    if not got.startswith(base):
        return None
    got = got[len(base) :]
    common = _common(got, want)
    return common, len(got) - common


def progress(before: str, value: str, text: str) -> int | None:
    """how many leading characters of TEXT the field shows after BEFORE, when it shows nothing else (else None)"""
    r = split(before, value, text)
    return r[0] if r is not None and r[1] == 0 else None


class Phase(enum.Enum):
    SEND = "send"
    AWAIT_CHANGE = "await-change"
    AWAIT_STILL = "await-still"
    DONE = "done"
    FAILED = "failed"


class Act(enum.Enum):
    KEY = "key"  # send text[state.k]
    BACKSPACE = "backspace"
    CARET = "caret"  # put the caret back at the end of the field (no key)
    READ = "read"
    STOP = "stop"


@dataclass(frozen=True)
class State:
    n: int  # characters to type
    phase: Phase = Phase.SEND
    k: int = 0  # characters of the text the settled field shows
    extra: int = 0  # characters after those that are not the text
    value: str | None = None
    shown: tuple[int, int] | None = None  # split() of value
    base: str | None = None  # the value when the last key or backspace went out
    last: Act = Act.KEY  # what went out last
    sent_t: float = 0.0
    changed_t: float = 0.0  # last change of the value
    unread_t: float | None = None  # since when the field cannot be read
    echo_t: float | None = None  # first change after the last send
    prev_echo_t: float | None = None  # the same for the key before
    still_s: float = STILL_S
    echo_s: float = ECHO_FIRST_S
    echo_seen_s: float = 0.0  # longest send -> first change of a key
    reformat_s: float = 0.0  # longest first change -> later change (timed by when the read that saw it was asked for)
    seen_change: bool = False
    best: int = 0  # most net characters (k - extra) a decision has seen
    stuck: int = 0  # decisions in a row that did not gain
    carets: int = 0
    total_repairs: int = 0
    first_wait_extended: bool = (
        False  # the first key's echo was waited for past ECHO_FIRST_S (FIRST_ECHO_WAIT)
    )
    first_wait_s: float = 0.0  # then: from the first key to its echo, or to the failure
    reason: str = ""
    left: bool = False  # done: the field showed the whole text, then left


@dataclass(frozen=True)
class Read:
    t: float
    value: str | None  # None: the field could not be read
    shown: (
        tuple[int, int] | None
    )  # split() of value; None: not the text plus extra characters
    # when the read was asked for; the value is no older than this. Left out, it is T (no reader latency known: the strict reading)
    issued: float | None = None
    # the device is measurably starved at this read (run() sets it: slow recent reads, or Ports.starved): FIRST_ECHO_WAIT only
    starved: bool = False

    def __post_init__(self) -> None:
        if self.issued is None:
            object.__setattr__(self, "issued", self.t)


def _learn(st: State, latency: float) -> State:
    reformat = max(st.reformat_s, latency)
    return replace(
        st,
        reformat_s=reformat,
        still_s=min(STILL_CAP_S, max(st.still_s, 1.5 * reformat + 0.05)),
    )


def _fail(st: State, reason: str) -> tuple[State, Act]:
    return replace(st, phase=Phase.FAILED, reason=reason), Act.STOP


def decide(st: State, shown: tuple[int, int] | None, t: float) -> tuple[State, Act]:
    """the field has settled: what to send next, done, or failed"""
    if shown is None:
        return _fail(st, "changed")
    k, extra = shown
    confirmed = st.k
    st = replace(st, k=k, extra=extra, changed_t=t)
    if extra == 0 and k >= st.n:
        return replace(st, phase=Phase.DONE), Act.STOP
    net = k - extra
    if net > st.best:
        st = replace(st, best=net, stuck=0)
    elif (
        st.base is not None
    ):  # not the first decision: the last key or backspace gained nothing
        if st.stuck >= MAX_REPAIRS:
            return _fail(st, "extra" if extra else "lost")
        st = replace(st, stuck=st.stuck + 1, total_repairs=st.total_repairs + 1)
    if extra and k < confirmed and st.last is not Act.CARET:
        # characters already confirmed are no longer where they were: a key went in mid-text
        if st.carets >= MAX_CARET:
            return _fail(st, "caret")
        return replace(st, phase=Phase.SEND, carets=st.carets + 1), Act.CARET
    return replace(st, phase=Phase.SEND), Act.BACKSPACE if extra else Act.KEY


def start(n: int, t: float, before: str = "") -> tuple[State, Act]:
    st = State(n=n, value=before, changed_t=t, sent_t=t)
    return decide(st, (0, 0), t)


def sent(st: State, t: float, ok: bool, act: Act = Act.KEY) -> tuple[State, Act]:
    """the key (or backspace) went out. OK False (the injector did not finish it) changes nothing: the field's value says
    whether it arrived, and a key that did not is sent again like one the app wrote over."""
    del ok
    prev = (
        st.echo_t if st.last is Act.KEY else None
    )  # a late write is timed from the last key's echo only
    if (
        act is Act.KEY
    ):  # a slow moment does not pin every later key at the cap: the window decays, and this key's changes grow it again
        st = replace(st, still_s=max(STILL_S, st.still_s * STILL_DECAY))
    return replace(
        st,
        phase=Phase.AWAIT_CHANGE,
        sent_t=t,
        base=st.value,
        last=act,
        prev_echo_t=prev,
        echo_t=None,
    ), Act.READ


def caret_moved(st: State, t: float, moved: bool) -> tuple[State, Act]:
    """the caret is at the end again (MOVED), or the field could not take it (multi-line, right-to-left, no observer verb)"""
    if not moved:
        return _fail(st, "caret")
    # the deletions a moved caret needs are not lost ground: count gains from here (MAX_CARET bounds the moves)
    st = replace(st, last=Act.CARET, changed_t=t, best=st.k - st.extra - 1, stuck=0)
    return decide(st, (st.k, st.extra), t)


def step(st: State, r: Read) -> tuple[State, Act]:
    """one read of the field: the next state and what to do"""
    if st.phase in (Phase.DONE, Phase.FAILED):
        return st, Act.STOP
    if st.phase is Phase.SEND:
        return st, Act.READ
    if r.value is None:
        since = r.t if st.unread_t is None else st.unread_t
        if r.t - since >= UNREADABLE_S:
            if st.phase is Phase.AWAIT_STILL and st.shown == (st.n, 0):
                return replace(st, phase=Phase.DONE, k=st.n, left=True), Act.STOP
            return _fail(st, "unreadable")
        return replace(st, unread_t=since), Act.READ
    st = replace(st, unread_t=None, shown=r.shown)
    changed = r.value != st.value
    # when the read that saw this value was asked for (Read sets it): app latencies are timed by it, so the reader's own
    # latency is not learned as the app's (a 3.9 s read used to pin the still window at its cap for every later key)
    asked = r.t if r.issued is None else r.issued
    if st.phase is Phase.AWAIT_CHANGE:
        if changed:
            st = replace(
                st,
                value=r.value,
                changed_t=r.t,
                echo_t=r.t,
                seen_change=True,
                phase=Phase.AWAIT_STILL,
            )
            if st.first_wait_extended and st.k == 0 and st.first_wait_s == 0.0:
                st = replace(
                    st, first_wait_s=r.t - st.sent_t
                )  # reported: how long the late first echo took
            if st.last is not Act.KEY:
                return (
                    st,
                    Act.READ,
                )  # a backspace's echo: no echo time and no reformat time learned
            if (
                r.shown is not None
                and r.shown[0] <= st.k
                and r.shown[1] <= st.extra
                and st.prev_echo_t is not None
            ):
                # the field changed without the key: the app writing the previous key's value late. A key waiting in
                # UIKit's queue then is lost inside that write; the app's round trip is at least this long.
                return _learn(st, asked - st.prev_echo_t), Act.READ
            seen = max(st.echo_seen_s, r.t - st.sent_t)
            return replace(
                st, echo_seen_s=seen, echo_s=min(ECHO_MAX_S, max(ECHO_MIN_S, 3 * seen))
            ), Act.READ
        if r.t - st.sent_t >= st.echo_s:
            if not st.seen_change:
                waited = r.t - st.sent_t
                if (
                    st.last is Act.KEY
                    and st.k == 0
                    and r.starved
                    and waited < FIRST_ECHO_CAP_S
                ):
                    # FIRST_ECHO_WAIT: still unchanged on a starved device: keep waiting for this key, nothing is sent
                    return replace(st, first_wait_extended=True), Act.READ
                if st.first_wait_extended:
                    st = replace(st, first_wait_s=waited)
                # nothing this reader can see has changed since typing began: it may not see the field at all, and a key
                # sent again could arrive twice. Stop instead of guessing.
                return _fail(st, "unobserved")
            return decide(st, r.shown, r.t)
        return st, Act.READ
    # AWAIT_STILL
    if changed:
        if st.echo_t is not None and asked - st.echo_t >= UNSTABLE_S:
            # still changing this long after the echo: a read asked for UNSTABLE_S after it saw a new value. Only a change
            # counts, and only from when its read was asked for: a quiet field always gets its still window, and the reader's
            # own latency is not the app changing. MEASURED (typing-8dev, 8 devices on 8 vCPUs): the read after the echo took
            # 3.9 s and returned the reformat "(2"; the learned 2.5 s window then ran past UNSTABLE_S and failed a field that held
            # the right value (both canary failures, error=verify reason=unstable after one key).
            return _fail(st, "unstable")
        st = replace(st, value=r.value, changed_t=r.t)
        if st.echo_t is not None and st.last is Act.KEY:
            st = _learn(st, asked - st.echo_t)
        return st, Act.READ
    if r.t - st.changed_t >= st.still_s:
        return decide(st, r.shown, r.t)
    return st, Act.READ


class Ports(Protocol):
    def key(
        self, index: int
    ) -> bool: ...  # one HID key, text[index]; False: the injector did not finish

    def backspace(self) -> bool: ...

    def caret_end(
        self,
    ) -> (
        bool
    ): ...  # the caret to the end of a single-line left-to-right field; False: not done

    def read(self) -> str | None: ...

    def now(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...

    # optional: is the app's main thread measurably waiting for a CPU since the last call (None: not known). run() asks it only
    # while a first key's echo is awaited (FIRST_ECHO_WAIT).
    # def starved(self) -> bool | None: ...


@dataclass(frozen=True)
class Outcome:
    ok: bool
    state: State
    value: str | None
    trace: tuple[
        tuple[float, str, int, str], ...
    ] = ()  # (s since start, phase, characters shown, action): no values


def run(
    ports: Ports,
    before: str,
    text: str,
    *,
    poll_s: float = 0.015,
    budget_s: float | None = None,
    measure: Callable[[str, str, str], tuple[int, int] | None] = split,
    trace: bool = False,
) -> Outcome:
    """type TEXT into a field that held BEFORE, one acknowledged key at a time; returns within budget_s (default budget())"""
    t0 = ports.now()
    rows: list[tuple[float, str, int, str]] = []
    read_s = 0.0  # the slowest read so far: the default budget grows with it, within READ_SLACK_CAP_S per character
    recent: list[float] = []  # the last STARVED_READS read latencies (FIRST_ECHO_WAIT)
    starved_port = getattr(ports, "starved", None)

    def deadline() -> float:
        extra = FIRST_ECHO_CAP_S - ECHO_FIRST_S if st.first_wait_extended else 0.0
        return t0 + (
            budget_s if budget_s is not None else budget(len(text), read_s) + extra
        )

    st, act = start(len(text), t0, before)
    for _ in range(MAX_STEPS * max(1, len(text))):
        if act is Act.STOP:
            break
        if ports.now() >= deadline():
            st = replace(st, phase=Phase.FAILED, reason="deadline")
            break
        if act is Act.KEY:
            st, act = sent(st, ports.now(), ports.key(st.k), Act.KEY)
        elif act is Act.BACKSPACE:
            st, act = sent(st, ports.now(), ports.backspace(), Act.BACKSPACE)
        elif act is Act.CARET:
            st, act = caret_moved(st, ports.now(), ports.caret_end())
        else:
            asked = ports.now()
            value = ports.read()
            read_s = max(read_s, ports.now() - asked)
            recent = (recent + [ports.now() - asked])[-STARVED_READS:]
            starved = False
            if st.phase is Phase.AWAIT_CHANGE and not st.seen_change and st.k == 0:
                starved = max(recent) >= STARVED_READ_S or bool(
                    starved_port and starved_port()
                )
            if ports.now() >= deadline():
                # a read that returns past the budget decides nothing: a quiet, correct value seen that late was never seen
                # to stay still (review of #1501, F1: one read of 20 s or more on a 1-character fill passed)
                st = replace(st, phase=Phase.FAILED, reason="deadline")
                break
            shown = None if value is None else measure(before, value, text)
            phase, last = st.phase, st.value
            st, act = step(st, Read(ports.now(), value, shown, asked, starved))
            if trace and (
                act is not Act.READ or st.phase is not phase or value != last
            ):
                rows.append(
                    (
                        round(ports.now() - t0, 3),
                        st.phase.value,
                        -1 if shown is None else shown[0],
                        act.value,
                    )
                )
            if act is Act.READ:
                ports.sleep(poll_s)
    else:
        st = replace(st, phase=Phase.FAILED, reason="steps")
    return Outcome(st.phase is Phase.DONE, st, st.value, tuple(rows))


def compare_kind(before: str, value: str, text: str) -> str:
    """how the final value was judged: 'length' (bullets), 'content' (the exact text), 'insertion' or 'formatted'"""
    if secure(value):
        return "length"
    if value == before + text:
        return "content"
    if any(value == before[:p] + text + before[p:] for p in range(len(before))):
        return "insertion"
    return "formatted"


def mismatch(
    before: str, value: str | None, text: str, *, secret: bool, shown: int
) -> str:
    """the error line for a field that does not hold TEXT: expected and got, or (a secret, or a secure field) lengths and
    positions only"""
    if value is None:
        return f"the field could not be read after typing {len(text)} characters"
    if secret or secure(value) or secure(before):
        if secure(value):
            got = len(value) - (len(before) if secure(before) else 0)
        else:
            got = len(_alnum(value)) - len(_alnum(before))
        return f"the field shows {max(got, 0)} characters where {len(text)} were typed (it matched up to position {shown})"
    return f"the field shows {value!r} where {text!r} was typed after {before!r} (it matched up to position {shown})"


@dataclass(frozen=True)
class Erased:
    deleted: int  # backspaces that shortened the field
    value: str | None
    sent: int
    reason: str = ""  # why it stopped before COUNT with text left


def erase(
    ports: Ports,
    count: int,
    *,
    poll_s: float = 0.015,
    budget_s: float | None = None,
    placeholder: Callable[[str], bool] | None = None,
) -> Erased:
    """Maestro eraseText into a controlled field: up to COUNT backspaces, each sent once the field has stopped changing after
    the last, until the field is empty. MEASURED (hid-typing, 8 devices): 20 backspaces at 25 ms into a reformatting field left
    "(999" of "(999) 888-7777" in 14 of 16 erases; the next fill then followed the leftover. A backspace the app's write
    took back (the field did not shorten) is sent again after the caret is put back at the end, at most MAX_REPAIRS times in
    a row. Bounded like run(): reason "deadline", "unstable", "unreadable" (value None), "unobserved", "stuck" or "steps".

    It succeeds only on a positive observation: COUNT deletions seen, or the field seen empty. PLACEHOLDER (a reader that
    cannot tell an empty field from one holding its placeholder text, an older observer) says which values may be the
    placeholder: such a value is empty only when a backspace leaves it unchanged; one that shortens held real text."""
    t0 = ports.now()
    read_s = 0.0  # the slowest read so far (budget(), as in run())

    def past_deadline() -> bool:
        return ports.now() >= t0 + (
            budget_s if budget_s is not None else budget(count, read_s)
        )

    still, echo_wait, echo_seen = STILL_S, ECHO_FIRST_S, 0.0
    value = ports.read()
    if value is None:
        return Erased(0, None, 0, "unreadable")
    deleted = sent = misses = steps = 0

    asked = 0.0  # when the latest read was asked for

    def read() -> tuple[str | None, str]:
        """the next read, or the reason to stop"""
        nonlocal steps, asked, read_s
        steps += 1
        if past_deadline():
            return None, "deadline"
        if steps > MAX_STEPS * max(1, count):
            return None, "steps"
        ports.sleep(poll_s)
        t_bad = asked = ports.now()
        cur = ports.read()
        read_s = max(read_s, ports.now() - asked)
        while cur is None:
            if ports.now() - t_bad >= UNREADABLE_S or past_deadline():
                return None, "unreadable"
            ports.sleep(poll_s)
            asked = (
                ports.now()
            )  # each attempt is timed by its own ask (review of #1501, N1)
            cur = ports.read()
            read_s = max(read_s, ports.now() - asked)
        if (
            past_deadline()
        ):  # as in run(): a read that returns past the budget decides nothing
            return None, "deadline"
        return cur, ""

    while deleted < count and value:
        if past_deadline():
            return Erased(deleted, value, sent, "deadline")
        if misses:
            ports.caret_end()  # a missed backspace: the caret may have moved; where it cannot be moved, try as it is
        still = max(
            STILL_S, still * STILL_DECAY
        )  # as in sent(): one slow moment does not pin every later backspace at the cap
        ports.backspace()
        sent += 1
        t_sent = ports.now()
        cur: str | None = value
        while cur == value and ports.now() - t_sent < echo_wait:
            cur, why = read()
            if why:
                return Erased(
                    deleted, None if why == "unreadable" else value, sent, why
                )
        if (
            cur == value
        ):  # nothing changed: written over, or this reader does not see the field
            if placeholder is not None and placeholder(value):
                return Erased(
                    deleted, "", sent
                )  # a backspace left the placeholder as it was: the field is empty
            if not deleted and not echo_seen:
                return Erased(deleted, value, sent, "unobserved")
            misses += 1
            if misses > MAX_REPAIRS:
                return Erased(deleted, value, sent, "stuck")
            continue
        echo_seen = max(echo_seen, ports.now() - t_sent)
        echo_wait = min(ECHO_MAX_S, max(ECHO_MIN_S, 3 * echo_seen))
        first = changed = ports.now()
        last = cur or ""
        while ports.now() - changed < still:  # the app may still reformat what is left
            cur, why = read()
            if why:
                return Erased(deleted, None if why == "unreadable" else last, sent, why)
            if cur != last:
                # still changing (as in step(): a quiet field gets its window)
                if asked - first >= UNSTABLE_S:
                    return Erased(deleted, last, sent, "unstable")
                still = min(STILL_CAP_S, max(still, 1.5 * (asked - first) + 0.05))
                last, changed = cur or "", ports.now()
        # shorter, or the last character went and the placeholder shows (never a revert to the old value)
        if len(last) < len(value) or (
            last != value and placeholder is not None and placeholder(last)
        ):
            deleted += 1
            misses = 0
        else:
            misses += 1
            if misses > MAX_REPAIRS:
                return Erased(deleted, last, sent, "stuck")
        value = last
    return Erased(deleted, value, sent)
