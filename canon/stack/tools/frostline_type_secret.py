"""cv-ci r2: typing a flow secret into a controlled text field, checked without revealing it.

MEASURED flow-speed r2, DemoApp at 4 devices: the flow's ${PHONE} from its env file is a secret, typed into a controlled,
formatted text field with no check: 9-10 of 14 characters arrived at 120 ms per key, buy, list and wallet-connect failed
3/3; at 1 device they passed. A flow secret typed into a field whose last tapped class is a controlled text input gets type's
own check: once the field's values settled, the paced plan (CONTROLLED_KEY_GAP_MS), a settled compare and slower retypes
(frostline.secret_check). Not the per-key echo (type_echo): MEASURED at 4 devices it confirmed 4 of 10 characters against a stale
prefilled value and gave up without a retype. Its reads are forgotten (FORGET_READS) and no value, prefix or key reaches the
report: lengths and verdicts only. Other secrets keep the unchecked HID plan.
FROSTLINE_FLOW_SECRET_CHECK=0: off (the unchecked plan for every flow secret)."""

import os
import time
from collections.abc import Callable, Hashable, Mapping

FLOW_SECRET_CHECK = os.environ.get("FROSTLINE_FLOW_SECRET_CHECK", "1") != "0"
# While a secret is typed and checked (and until the next type), every field read is forgotten (its command and answer files
# are removed once read), not only the keyed-hash reads: the check of a secret typed into a plain field reads that field's text.
FORGET_READS = [False]


def _subseq(a: str, b: str) -> bool:
    it = iter(b)
    return all(c in it for c in a)


def _alnum(v: object) -> str:
    return "".join(c for c in str(v).casefold() if c.isalnum())


def flow_secret_check(
    state: Mapping[str, object],
    paced_on: bool,
    controlled_class: Callable[[object], bool],
) -> bool:
    return FLOW_SECRET_CHECK and paced_on and controlled_class(state.get("_field_cls"))


def settled(
    read: Callable[[], Hashable], still: float = 0.3, cap: float = 2.0
) -> Hashable:
    """READ()'s value once it stopped changing (STILL s, at most CAP s). MEASURED (DemoApp at 4 devices): the flow selects a
    prefilled phone and erases it right before typing, and 137 ms later the field still read the old value; a check whose
    "before" is that stale value cannot tell what arrived."""
    end = time.monotonic() + cap
    last = read()
    since = time.monotonic()
    while time.monotonic() < end:
        time.sleep(0.1)
        cur = read()
        if cur != last:
            last, since = cur, time.monotonic()
        elif time.monotonic() - since >= still:
            break
    return last


def formatted(
    before: str | None,
    after: str,
    text: str,
    retyped: int,
    gap: int,
    verdict: Callable[[str, str], str | None],
) -> dict[str, object] | None:
    """MEASURED (DemoApp at 4 devices: "the field held 12 of 10 characters" for a phone field that formats "2025550101" as
    "(202) 555-0101"): a secret typed into a plain formatting field is judged by the formatting rule (#1200) as a non-secret is;
    only the verdict leaves this process. None: not a formatted match."""
    b0 = before or ""
    got = after[len(b0) :] if b0 and after.startswith(b0) else after
    if verdict(got, text) != "same":
        return None
    plural = "s" if retyped > 1 else ""
    r: dict[str, object] = {
        "check": "ok: formatted"
        if not retyped
        else f"ok: formatted after {retyped} retype{plural}",
        "compare": "formatted",
    }
    if retyped:
        r["retype_gap_ms"] = gap
    return r
