#!/usr/bin/env python3
"""The Python secret scrubber (what `frostline report` used, before the Go core took the bug bundle over: domain/redact is the Go
twin, and tests/go oracles hold the two equal). Python callers that still print log text go through it: the app-exit line, a stop's
--why, `frostline test` and the autopsy. It goes when the last of them moves.

  scrub_bytes(data, secrets, redact_ip_email)   known secret values, token / password / cookie / Authorization / API key / JWT /
                                                private key / e-mail / public-IP shapes -> <redacted>
  scrub_text(text, secrets)                     str in, str out
  gather_secrets(cfg, run_dir, redact_file)     the lab fixtures' secret values (plus a --redact FILE)
"""

import bisect
import heapq
import json
import os
import re
from array import array
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Protocol


class _Config(Protocol):
    stack: Path


def _is_public_ip(octets: Sequence[int]) -> bool:
    a, b = octets[0], octets[1]
    if a == 10 or a == 127:
        return False
    if a == 0 or a == 169:  # "0.x", link-local 169.254
        if a == 169 and b == 254:
            return False
        return a != 0 or any(octets)
    if a == 172 and 16 <= b <= 31:
        return False
    if a == 192 and b in (168, 0):
        return False
    return True


def _redact_email(m: re.Match[bytes]) -> bytes:
    raw = m.group(0).decode("utf-8", "replace")
    host = raw.rsplit("@", 1)[-1].lower()
    if host.endswith((".test", ".invalid")) or host in (
        "example.com",
        "example.org",
        "example.net",
    ):
        return m.group(0)  # example/test addresses are not real
    return b"<redacted>"


def _redact_ip(m: re.Match[bytes]) -> bytes:
    raw = m.group(0).decode("utf-8", "replace")
    if raw.replace(".", "").isdigit() and len(raw.split(".")) == 4:
        try:
            return (
                m.group(0)
                if not _is_public_ip(tuple(int(x) for x in raw.split(".")))
                else b"<redacted>"
            )
        except ValueError:
            pass
    return m.group(0)  # e.g. "127.0.0.1": keep loopback, drop the rest in _is_public_ip


# ------------------------------------------------------------------------------------------------ the shapes
TOKEN_SHAPES = (
    rb"\bgh[pousr]_[A-Za-z0-9]{20,}\b",  # GitHub tokens
    rb"\bAKIA[0-9A-Z]{16}\b",  # AWS access key id
    rb"\bASIA[0-9A-Z]{16}\b",  # AWS temp access key id
    rb"\bAIza[0-9A-Za-z_-]{35}\b",  # Google API key
    rb"\bsk-[A-Za-z0-9_-]{20,}\b",  # OpenAI / Anthropic style
    rb"\bxox[baprs]-[A-Za-z0-9-]{10,}\b",  # Slack tokens
    rb"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b",  # JWT (three segments)
    rb"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b",  # JWT (two segments)
    rb"(?i)authorization\s*:\s*(?:bearer\s+)?[A-Za-z0-9._~+/=-]{8,}",  # Authorization header (or its value)
    rb"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}",  # standalone Bearer token
    rb"-----BEGIN (?:[A-Z0-9]+ ){0,3}PRIVATE KEY-----(?:[^-]|-(?!----))*+-----END (?:[A-Z0-9]+ ){0,3}PRIVATE KEY-----",  # PEM private key; linear (SEC-2514), possessive (SEC-2527-r2 N1), pem_keys adds the old shape's
    rb"(?i)\bcookie2?\s*:\s*[^\r\n]{1,4096}",  # Cookie / Set-Cookie header values
    rb"(?<=://)[^\s/@:]{1,128}:[^\s/@]{1,256}(?=@)",  # scheme://user:password@host
)

KEYS_RE = rb"(?i)\b(?:api[_-]?key|apikey|client[_-]?secret|secret[_-]?key|access[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|password|passwd|pwd|token|secret)\b"
# lane net-replay r2 (REVIEW-1285 pre-existing 1): no \b before the name, so FROSTLINE_NET_TOKEN=, APP_SECRET= and MY_API_KEY=
# (an underscore is a word character) are scrubbed too; a letter or digit next to the name still is not a match
ASSIGN_RE = rb'(?i)((?<![A-Za-z0-9])(?:api[_-]?key|apikey|client[_-]?secret|secret[_-]?key|access[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|password|passwd|pwd|token|secret)(?![A-Za-z0-9])["\']?\s*[:=]\s*)("[^"]{1,128}"|\'[^\']{1,128}\'|[^\s"\'&,;}\]]{1,128})'

EMAIL_RE = rb"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}"
IP_RE = rb"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\d.])"

# scoreboard shapes (L4-0139 / L4-0149 / L4-0151)
SECRET_SHAPE = rb"Fl-[A-Za-z0-9_-]{12,}"
USER_SHAPE = (
    rb"(?:frosty|labadmin)[0-9a-f]{6}(?:\.test|@frostline\.test|@lab\.invalid)?"
)


PEM_SLOT = 10  # TOKEN_SHAPES' PEM shape, which pem_keys runs with the old shape's walks
PEM_AT = re.compile(rb"-----(BEGIN|END)")  # where a marker of the old shape starts
PEM_RUN = re.compile(rb"[A-Z0-9 _-]*")  # the old shape's words, its markers among them
PEM_KEY = re.compile(rb"PRIVATE KEY-----")
COOKIE_NAME = re.compile(rb"(?i)cookie")  # the cookie slot can match
LINE_BREAK = re.compile(rb"[\r\n]")
Cut = tuple["array[int]", "array[int]"]


def pem_keys(data: bytes) -> bytes:
    """Hide every private key one of the PEM shapes before hid, never less than any of them, and every cookie value the cookie slot
    after them hid. The orders before: main Python (the linear shape, then cookies), Python before SEC-2514 (the old shape: words
    any of [A-Z0-9 _-], body anything, then cookies) and main Go (the linear shape, cookies, then the old shape over what they
    left). A key span may run over a "Cookie:" name, and a <redacted> may join a cookie's line to the next, so the cookie slot,
    which still runs after, would not meet what it met in those orders: the cookie spans in each order's text
    join the union too. The old shape, cubic as a regex on runs of markers, is walked: a marker's words end with its run of
    [A-Z0-9 _-], a bisect over the ends of PRIVATE KEY----- gives the longest, another over the END markers the first END after
    them. A few integers per marker, whatever the input. A cookie value that stops before its line ends hides the rest of the
    line: an order's window could end inside a URL's user:password, and the URL slot after would not meet what it met in another
    order. Go's pemKeys hides at least this; it also hides main Go's folded cookies and PGP blocks."""
    if b"-----BEGIN" not in data:
        return data
    strict: Cut = (array("q"), array("q"))
    for m in TOKEN_RE[PEM_SLOT].finditer(data):
        strict[0].append(m.start())
        strict[1].append(m.end())
    keys = array("q", (m.end() for m in PEM_KEY.finditer(data)))
    old: Cut = (array("q"), array("q"))
    for s, e in _pem_walk(data, keys, None):
        old[0].append(s)
        old[1].append(e)
    hidden: list[Cut] = []
    cut = strict
    if COOKIE_NAME.search(data):
        read, hide_l = _cookies_after(data, strict)
        hidden = [hide_l, _cookies_after(data, old)[1]]
        cut = _union(strict, read)
    out, pos = bytearray(), 0
    for s, e in heapq.merge(
        *(zip(*spans, strict=True) for spans in (strict, old, *hidden)),
        _pem_walk(data, keys, cut),
    ):
        if s >= pos:
            out += data[pos:s]
            out += b"<redacted>"
        pos = max(pos, e)
    return bytes(out + data[pos:]) if out else data


def _union(a: Cut, b: Cut) -> Cut:
    """The spans of a and b, sorted and apart: overlapping ones are one."""
    out: Cut = (array("q"), array("q"))
    for s, e in heapq.merge(zip(*a, strict=True), zip(*b, strict=True)):
        if out[0] and s < out[1][-1]:
            out[1][-1] = max(out[1][-1], e)
        else:
            out[0].append(s)
            out[1].append(e)
    return out


def _cookies_after(data: bytes, cut: Cut) -> tuple[Cut, Cut]:
    """The cookie slot's spans in data as it reads with cut's spans (sorted, apart) as <redacted>, as positions in data: read
    stops where the slot's shape does (the text the walk after it reads), hidden takes a long line's rest too. A span that ends
    inside a <redacted> takes all of it. The matches come in order, so one line end serves every match on its line."""
    text, at, marks = (
        bytearray(),
        0,
        array("q"),
    )  # marks: where each <redacted> starts in text
    for s, e in zip(*cut, strict=True):
        text += data[at:s]
        marks.append(len(text))
        text += b"<redacted>"
        at = e
    text += data[at:]

    def back(p: int, end: bool) -> int:
        i = bisect.bisect_right(marks, p) - 1
        if i < 0:
            return p
        if p < marks[i] + 10:
            return cut[1][i] if end and p > marks[i] else cut[0][i]
        return p - marks[i] - 10 + cut[1][i]

    read: Cut = (array("q"), array("q"))
    hidden: Cut = (array("q"), array("q"))
    line_end = -1
    for m in TOKEN_RE[PEM_SLOT + 1].finditer(text):
        at, end = back(m.start(), False), m.end()
        read[0].append(at)
        read[1].append(back(end, True))
        if end < len(text) and text[end] not in b"\r\n":
            if end > line_end:
                found = LINE_BREAK.search(text, end)
                line_end = found.start() if found else len(text)
            end = line_end
        hidden[0].append(at)
        hidden[1].append(back(end, True))
    return read, hidden


def _pem_marks(data: bytes, cut: Cut | None) -> Iterator[tuple[int, bool, int, int]]:
    """The old shape's markers in the text as `cut` leaves it (None: as it is), with where their words start and may end. A marker in
    a cut span is gone, and words stop where one starts: the span reads <redacted>."""
    run = c = 0
    for at in PEM_AT.finditer(data):
        s, words = at.start(), at.end()
        if run <= s:  # a run holds every marker in it: each run is read once
            run = next(PEM_RUN.finditer(data, s)).end()
        last = run
        if cut is not None:
            while c < len(cut[0]) and cut[1][c] <= s:
                c += 1
            if c < len(cut[0]) and cut[0][c] < words:
                continue
            last = min(run, cut[0][c]) if c < len(cut[0]) else run
        yield s, at[1] == b"END", words, last


def _pem_walk(
    data: bytes, keys: "array[int]", cut: Cut | None
) -> Iterator[tuple[int, int]]:
    """The old shape's spans, as re.sub finds them: from each BEGIN outside the last span, with the longest words that still have an
    END after them, to the first END after those words, with that END's longest words."""
    ends, fits = array("q"), array("q")
    for s, end, words, last in _pem_marks(data, cut):
        if (
            end
            and (i := bisect.bisect_right(keys, last) - 1) >= 0
            and keys[i] >= words + 16
        ):
            ends.append(s)
            fits.append(keys[i])
    pos = 0
    for s, end, words, last in _pem_marks(data, cut):
        if not end and s >= pos and ends:
            if (i := bisect.bisect_right(keys, min(last, ends[-1])) - 1) >= 0 and keys[
                i
            ] >= words + 16:
                pos = fits[bisect.bisect_left(ends, keys[i])]
                yield s, pos


def _compile_shapes() -> list[re.Pattern[bytes]]:
    out = []
    for p in TOKEN_SHAPES:
        out.append(re.compile(p, re.DOTALL))
    out.append(re.compile(SECRET_SHAPE))
    out.append(re.compile(USER_SHAPE))
    return out


TOKEN_RE = _compile_shapes()
ASSIGN_VALUE_RE = re.compile(ASSIGN_RE)


# lab 4 L4-0189 (dogfood 4.34 #10): internal names that must not reach a user's bundle, with their public spelling. The runner's
# run directory is STATE/demoapp-launch/r/ (the CLI prints STATE/launch/r/, a symlink to it); every path in run records, the
# session and the logs is rewritten. The audit refuses a bundle that still holds one (BANNED, in file contents or names).
INTERNAL_NAMES = ((re.compile(rb"(?i)demoapp-launch"), b"launch"),)
BANNED = (re.compile(r"(?i)demoapp-launch"),)


def neutral_names(data: bytes) -> bytes:
    for rx, public in INTERNAL_NAMES:
        data = rx.sub(public, data)
    return data


# lab 4 t86: before canon4.26 (and with FROSTLINE_TEXT_LOG=1) the observer logged a text field's content on its stderr line,
# secure fields included: `frostline-text-cmd n=3 verb=type status=ok responder=UITextField after=<the text> queued_ms=4`.
# Only the length form `<N chars>` and `<nil>` stay.
TEXT_CMD_AFTER_RE = re.compile(
    rb"(frostline-text-cmd [^\n]*?\bafter=)(?!<\d+ chars>(?: |$)|<nil>(?: |$)|<redacted>)([^\n]*?)( queued_ms=|$)",
    re.MULTILINE,
)


def scrub_bytes(
    data: bytes, secrets: Iterable[str | bytes] = (), redact_ip_email: bool = True
) -> bytes:
    """Redact secret values and sensitive shapes from bytes. Returns the redacted bytes. Secrets may be str or bytes;
    the longest values are replaced first so a whole value is never masked by its own local part."""
    if not data:
        return data
    vals = sorted({_b(v) for v in secrets if v}, key=len, reverse=True)
    for v in vals:
        data = data.replace(v, b"<redacted>")
    data = TEXT_CMD_AFTER_RE.sub(
        lambda m: m.group(1) + b"<redacted>" + m.group(3), data
    )
    # key=value assignments: keep the key, redact the value (and re-run the bare-shape list inside the value)
    data = ASSIGN_VALUE_RE.sub(lambda m: m.group(1) + b"<redacted>", data)
    for i, rx in enumerate(TOKEN_RE):
        data = pem_keys(data) if i == PEM_SLOT else rx.sub(b"<redacted>", data)
    if redact_ip_email:
        data = re.sub(EMAIL_RE, _redact_email, data)
        data = re.sub(IP_RE, _redact_ip, data)
    return neutral_names(data)


def _b(v: str | bytes | bytearray) -> bytes:
    return v.encode("utf-8", "surrogatepass") if isinstance(v, str) else bytes(v)


def scrub_text(text: str, secrets: Iterable[str | bytes] = ()) -> str:
    """Convenience wrapper for str in, str out."""
    return scrub_bytes(text.encode("utf-8", "surrogatepass"), secrets).decode(
        "utf-8", "surrogatepass"
    )


def gather_secrets(
    cfg: _Config, run_dir: object, redact_file: str | os.PathLike[str] | None = None
) -> set[str]:
    """Known secret values to scrub: fixture secrets.json files (lab boxes), plus --redact FILE. Returns a set of str."""
    vals = set()
    fixtures = cfg.stack / "scoreboard" / "fixtures"
    if fixtures.is_dir():
        for p in fixtures.rglob("secrets.json"):
            try:
                obj = json.loads(p.read_text())
                if isinstance(obj, dict):
                    for v in obj.values():
                        if isinstance(v, str) and v:
                            vals.add(v)
            except (OSError, ValueError):
                continue
    if redact_file:
        try:
            obj = json.loads(Path(redact_file).read_text())
            if isinstance(obj, dict):
                vals.update(str(v) for v in obj.values() if v)
            elif isinstance(obj, list):
                vals.update(str(v) for v in obj if v)
        except (OSError, ValueError):
            pass
    return vals
