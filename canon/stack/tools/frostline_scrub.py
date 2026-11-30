#!/usr/bin/env python3
"""The Python secret scrubber (what `frostline report` used, before the Go core took the bug bundle over: domain/redact is the Go
twin, and tests/go oracles hold the two equal). Python callers that still print log text go through it: the app-exit line, a stop's
--why, `frostline test` and the autopsy. It goes when the last of them moves.

  scrub_bytes(data, secrets, redact_ip_email)   known secret values, token / password / cookie / Authorization / API key / JWT /
                                                private key / e-mail / public-IP shapes -> <redacted>
  scrub_text(text, secrets)                     str in, str out
  gather_secrets(cfg, run_dir, redact_file)     the lab fixtures' secret values (plus a --redact FILE)
"""

import json
import os
import re
from collections.abc import Iterable, Sequence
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


def _redact_assign(m: re.Match[bytes], value: bool = False) -> bytes:
    """Redact the value that follows a key = / key: / key= assignment, keeping the key name."""
    return m.group(0)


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
    rb"-----BEGIN(?:[A-Z0-9 _-]+)?PRIVATE KEY-----.*?-----END(?:[A-Z0-9 _-]+)?PRIVATE KEY-----",  # PEM private key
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
    for rx in TOKEN_RE:
        data = rx.sub(b"<redacted>", data)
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
