"""Network record / replay for one device (lane net-replay, design canon/docs/DESIGN-net-replay.md).

The app side is runtime/demoapp-launch/net_tape.m: an NSURLProtocol inserted only when a network mode is asked for. It
forwards every NSURLSession request to this broker. In record mode the app fetches live itself (its own CFNetwork, trust
and cookies) and posts the finished exchange; in replay mode it posts the request and plays back what the broker answers.
The broker is the only matcher: request keys are computed here, from the raw request, at record and at replay time.

Two channels, never one secret (review 1285 findings 1, 3, 9; root ruling A):
  guest   a unix socket in a fresh folder of the broker's (mode 0711, socket 0666). The broker admits a connection only when
          the kernel says the peer process (SO_PEERCRED + SO_PEERPIDFD) has an allowed uid AND lives in this device's
          cgroup (its app unit). Until the device is attached, a connection waits (bounded) for the attach. Ops: record,
          replay, uncovered. Nothing in the guest's environment is a secret: the hook gets the socket path and the broker's
          uid and pid, and checks the broker's identity (SO_PEERCRED) before it sends a byte.
  control a unix socket in a host-owned 0700 folder. Admitted only for a peer of the broker's own uid that is a native
          process (NoNewPrivs 0: no Landlocked device process is). Ops: status, stop, attach, egress.
Frames on both: 4-byte big-endian length, then one JSON object; one request and one reply per connection.

Tape: <project>/.frostline/tapes/<name>.tape.json (v2), mode 0600, written as the caller. Every folder on its path is a
real folder owned by root or the caller (none a link), and the tapes folder itself is the caller's, mode 0700.
  key      = METHOD, canonical URL, matched headers, content type, body digest (joined by U+241F)
  strict   = a key recorded once is answered once; the n-th request of a key gets its n-th recording. Past the end a request
             is a miss, except GET/HEAD and keys the tape holds two or more times with the same answer, which are served
             again and counted as `repeated` (--strict-count: never). Order across different keys is free.
  match    = exact apart from JSON key order and query parameter order. Every relaxation (ignored query names, clock
             values in queries, JSON without a content type, ignored body fields) is a named choice in the tape header,
             printed in every replay result.
  redact   = cookies, credential headers, credential-named JSON fields, token shapes, sensitive query values and redirect
             locations are replaced at record time. String placeholders and exact request body matching use a private key
             stored in a mode-0600 sidecar. Only tapes that scan clean can be shared.

CLI (slice 1, before the typed registry): python3 frostline_net.py broker|status|stop|attach ... (see main())."""

from __future__ import annotations

import argparse
import base64
import binascii
import fnmatch
import hashlib
import hmac
import json
import os
import re
import secrets
import select
import socket
import stat
import struct
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable
from typing import Any, Literal, NoReturn, TypeGuard

JsonObject = dict[str, Any]
JsonValue = None | bool | int | float | str | list[Any] | JsonObject
StrPath = str | os.PathLike[str]


TAPE_FORMAT = "frostline-net-tape"
TAPE_VERSION = 2
NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
SEP = "\u241f"
SAFE_METHODS = ("GET", "HEAD")

# bounds: everything a guest frame or a tape can size (finding 4, 6; ruling E)
MAX_BODY = 8 << 20  # one recorded body
MAX_TAPE_BYTES = 256 << 20  # every stored byte of a tape (urls, headers, bodies)
MAX_ENTRIES = 20000
MAX_FRAME = 12 << 20  # one guest frame (base64 of a capped body plus the envelope)
MAX_CONTROL_FRAME = 64 << 10
MAX_REPLY = 16 << 20  # what the hook accepts (kMaxReply in net_tape.m)
MAX_TAPE_FILE = MAX_TAPE_BYTES * 4 // 3 + (64 << 20)
MAX_HEADERS = 128  # per request or response
MAX_HEADER_VALUE = 16384
MAX_URL = 16384
MAX_JSON_DEPTH = 64
MAX_MISSES = 1000
MAX_UNCOVERED = 200
MAX_SECRETS = 512  # distinct redacted values one tape remembers
MAX_DELAY_MS = 600_000  # recorded timing is capped at 10 minutes per answer
MAX_TIMING_FACTOR = 100.0
MAX_CONNS = 32  # guest connections in flight; the rest are closed at once
CONN_DEADLINE = 30.0  # seconds one guest connection may take to send its frame
ATTACH_WAIT = 120.0  # seconds a guest connection waits for the device to be attached
SO_PEERPIDFD = 77  # Linux 6.5
_LEN = struct.Struct("!I")
_CRED = struct.Struct("=iII")

DEFAULT_MATCH = {
    "match_headers": [],  # request headers that are part of the key (stricter)
    "ignore_query": [],  # relaxations, all off by default:
    "time_query_values": [],  #   iso8601 / epoch query values match by name only
    "json_without_content_type": False,  # a JSON-looking body with no Content-Type hashed as JSON
    "ignore_body_fields": [],  #   dotted JSON paths left out of the body digest
}
RELAXATIONS = (
    "ignore_query",
    "time_query_values",
    "json_without_content_type",
    "ignore_body_fields",
)
DEFAULT_REDACT = {
    "sensitive_query": [
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "key",
        "api_key",
        "apikey",
        "sig",
        "signature",
        "auth",
        "code",
        "password",
        "session",
        "session_id",
        "sessionid",
        "secret",
        "client_secret",
        "auth_token",
        "jwt",
        "x-amz-*",
        "x-goog-*",
        "sv",
        "se",
        "sp",
        "skoid",
        "sktid",
    ],
    "response_fields": [],  # extra dotted JSON paths (* = any key or index) to redact
}
VOLATILE_KINDS = {"iso8601", "epoch"}
ISO8601 = re.compile(
    r"\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])[T ]([01]\d|2[0-3]):[0-5]\d(:[0-5]\d(\.\d{1,9})?)?"
    r"(Z|[+-]([01]\d|2[0-3]):?[0-5]\d)?"
)
EPOCH = re.compile(r"1[5-9]\d{8}(\d{3})?")  # seconds or milliseconds, 2017-2033
KEPT_REQUEST_HEADERS = {"content-type"}
DROPPED_RESPONSE_HEADERS = {
    "connection",
    "keep-alive",
    "transfer-encoding",
    "content-encoding",
    "content-length",
    "proxy-connection",
    "upgrade",
    "trailer",
    "te",
}
# response headers that differ between two identical answers (server clocks, timings, request ids)
VOLATILE_RESPONSE_HEADERS = (
    "date",
    "age",
    "expires",
    "server-timing",
    "x-response-time*",
    "x-runtime",
    "x-request-id",
    "request-id",
    "x-trace*",
    "traceparent",
    "cf-ray",
    "x-amz-*",
    "x-amzn-*",
    "x-cache*",
    "via",
)
URL_HEADERS = ("location", "content-location", "refresh", "link")
BAD_HEADER = re.compile(r"[\r\n\x00]")
HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,256}")
SECRET_KEY = re.compile(
    r"(?i)(token|secret|passw|api[_-]?key|apikey|credential|cookie|^auth(orization)?$|^session$|"
    r"session[_-]?id|^sid$|private[_-]?key|signature|^jwt$|^sas$)"
)
SECRET_HEADER = re.compile(
    r"(?i)^(authorization|proxy-authorization|cookie|set-cookie|x-api-key|api-key|x-auth.*|"
    r".*token.*|.*secret.*|.*session.*|x-csrf.*|x-xsrf.*)$"
)
# value shapes that are credentials wherever they appear (export.py OWN_RULES and frostline_report TOKEN_SHAPES agree)
SHAPES = [
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    (
        "pem",
        re.compile(
            r"-----BEGIN[A-Z0-9 _-]*PRIVATE KEY-----.*?(-----END[A-Z0-9 _-]*PRIVATE KEY-----|$)",
            re.S,
        ),
    ),
    ("aws", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "github",
        re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{20,}"),
    ),
    ("slack", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("google", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("sk", re.compile(r"\bsk-[A-Za-z0-9_-]{24,}")),
    ("bearer", re.compile(r"(?i)(?<=bearer )[A-Za-z0-9._~+/=-]{8,}")),
]
ASSIGN = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:[a-z_]*(?:token|secret|password|passwd|api[_-]?key|apikey|session[_-]?id|sid))"
    r'["\']?\s*[:=]\s*["\']?([^\s"\'&,;<>}\]]{4,512})'
)
OPAQUE = re.compile(
    r"[A-Za-z0-9+/_=-]{40,}"
)  # then: mixed upper, lower and digits (checked in Python, no lookahead)


class TapeError(ValueError):
    """A tape, policy, frame or folder that does not validate. code is a short typed reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# ---------- JSON with bounds ----------


def json_depth_ok(data: str | bytes, limit: int = MAX_JSON_DEPTH) -> bool:
    """True when the JSON text never nests deeper than limit (strings skipped). O(n), no recursion."""
    depth, in_str, esc = 0, False, False
    for c in data if isinstance(data, str) else data.decode("utf-8", "replace"):
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c in "[{":
            depth += 1
            if depth > limit:
                return False
        elif c in "]}":
            depth -= 1
    return True


def _no_dupes(pairs: list[tuple[str, Any]]) -> JsonObject:
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError("duplicate key")
    return d


def _no_constant(_c: str) -> NoReturn:
    raise ValueError("NaN or Infinity")


def strict_json(data: str | bytes, limit: int = MAX_JSON_DEPTH) -> JsonValue:
    """Parse JSON or raise ValueError: depth bounded, no duplicate keys, no NaN/Infinity (finding 12.3)."""
    text = data.decode("utf-8") if isinstance(data, (bytes, bytearray)) else data
    if not json_depth_ok(text, limit):
        raise ValueError("too deep")
    try:
        return json.loads(
            text, object_pairs_hook=_no_dupes, parse_constant=_no_constant
        )
    except RecursionError as e:
        raise ValueError("too deep") from e


# ---------- policy ----------


def _str_list(v: object, what: str) -> list[str]:
    if (
        not isinstance(v, list)
        or len(v) > 256
        or not all(isinstance(x, str) and 0 < len(x) <= 256 for x in v)
    ):
        raise TapeError("policy", f"{what} must be a list of at most 256 short strings")
    return list(v)


def load_match(raw: object = None) -> JsonObject:
    m: JsonObject = {
        k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULT_MATCH.items()
    }
    if raw is None:
        return m
    if not isinstance(raw, dict):
        raise TapeError("policy", "match must be an object")
    for k, v in raw.items():
        if k not in DEFAULT_MATCH:
            raise TapeError("policy", f"unknown match option {k!r}")
        if k == "json_without_content_type":
            if not isinstance(v, bool):
                raise TapeError("policy", "json_without_content_type is true or false")
            m[k] = v
        else:
            m[k] = _str_list(v, k)
    if not set(m["time_query_values"]) <= VOLATILE_KINDS:
        raise TapeError("policy", f"time_query_values takes {sorted(VOLATILE_KINDS)}")
    m["match_headers"] = sorted({h.lower() for h in m["match_headers"]})
    if not all(HEADER_NAME.fullmatch(h) for h in m["match_headers"]):
        raise TapeError("policy", "bad header name in match_headers")
    return m


def load_redact(raw: object = None) -> dict[str, list[str]]:
    r = {k: list(v) for k, v in DEFAULT_REDACT.items()}
    if raw is None:
        return r
    if not isinstance(raw, dict):
        raise TapeError("policy", "redact must be an object")
    for k, v in raw.items():
        if k not in DEFAULT_REDACT:
            raise TapeError("policy", f"unknown redact option {k!r}")
        r[k] = _str_list(v, k)
    return r


def load_policy(raw: object = None) -> JsonObject:
    """{match, redact} from the defaults plus a caller's {"match": {...}, "redact": {...}}. Unknown keys refused."""
    if raw is None:
        return {"match": load_match(), "redact": load_redact()}
    if not isinstance(raw, dict) or not set(raw) <= {"match", "redact"}:
        raise TapeError("policy", 'a policy is {"match": {...}, "redact": {...}}')
    return {
        "match": load_match(raw.get("match")),
        "redact": load_redact(raw.get("redact")),
    }


def relaxed(match: JsonObject) -> list[str]:
    """The relaxations a tape opted into, by name (printed in every replay result)."""
    out = []
    for k in RELAXATIONS:
        v = match.get(k)
        if v:
            out.append(k if v is True else "{}={}".format(k, ",".join(v)))
    return out


def _name_match(name: str, patterns: Iterable[str]) -> bool:
    n = name.lower()
    return any(fnmatch.fnmatchcase(n, p.lower()) for p in patterns)


# ---------- redaction ----------


class Redactor:
    """Stable same-shape placeholders: a value maps to a digest keyed with the private replay key rendered in the value's
    own character classes and length, so an app that checks a token's shape or length still accepts it. A JWT keeps its
    header and payload and loses its signature (an unsigned token is not a credential). Placeholders are remembered, so
    a value the app sends back that is already a placeholder stays as it is: replay matches on the placeholders."""

    def __init__(
        self, salt: bytes | None = None, placeholders: Iterable[str] = ()
    ) -> None:
        self.salt = salt or secrets.token_bytes(32)
        self.placeholders: set[str] = set(placeholders)
        self.secrets = {}  # real value -> placeholder (record time only, never stored)
        self.lock = threading.RLock()
        self.dropped = 0

    def _stream(self, value: str, n: int) -> bytes:
        out, i = b"", 0
        while len(out) < n:
            out += hmac.new(
                self.salt,
                b"%d\0" % i + value.encode("utf-8", "surrogatepass"),
                hashlib.sha256,
            ).digest()
            i += 1
        return out

    def _shape(self, value: str) -> str:
        if len(value) > 4096:
            return (
                "frostline-redacted-"
                + hmac.new(
                    self.salt, value.encode("utf-8", "surrogatepass"), hashlib.sha256
                ).hexdigest()[:24]
            )
        hexish = re.fullmatch(r"[0-9a-f]+|[0-9A-F]+", value) is not None
        rnd = self._stream(value, len(value))
        out = []
        for c, b in zip(value, rnd, strict=False):
            if hexish and c in "0123456789abcdefABCDEF":
                h = "0123456789abcdef"[b % 16]
                out.append(h.upper() if c.isupper() else h)
            elif "0" <= c <= "9":
                out.append("0123456789"[b % 10])
            elif "a" <= c <= "z":
                out.append("abcdefghijklmnopqrstuvwxyz"[b % 26])
            elif "A" <= c <= "Z":
                out.append("ABCDEFGHIJKLMNOPQRSTUVWXYZ"[b % 26])
            else:
                out.append(c)
        p = "".join(out)
        if (
            p == value
        ):  # a value too short or without letters/digits to change: make it visibly redacted
            p = "frostline-redacted-" + self._stream(value, 6).hex()
        return p

    def placeholder(self, value: str) -> str:
        """The placeholder of value (value itself when it already is one, or empty)."""
        if not value or value in self.placeholders:
            return value
        with self.lock:
            p = self.secrets.get(value)
            if p is None:
                m = SHAPES[0][1].fullmatch(value)
                if m and value.count(".") == 2:
                    head, payload, sig = value.split(".")
                    p = f"{head}.{payload}.{self._shape(sig)}"
                else:
                    p = self._shape(value)
                if len(self.secrets) < MAX_SECRETS:
                    self.secrets[value] = p
                else:
                    self.dropped += 1
                self.placeholders.add(p)
            return p

    def known(self, text: str) -> str:
        """text with every remembered secret value replaced by its placeholder."""
        if not text or not self.secrets:
            return text
        with self.lock:
            vals = sorted(
                (v for v in self.secrets if len(v) >= 6), key=len, reverse=True
            )
        if not vals:
            return text
        rx = re.compile("|".join(re.escape(v) for v in vals))
        return rx.sub(lambda m: self.secrets[m.group(0)], text)

    def shapes(self, text: str, assignments: bool = True) -> str:
        """text with every credential shape (and, unless the text is JSON, NAME=value of a credential name) replaced."""
        for _, rx in SHAPES:
            text = rx.sub(lambda m: self.placeholder(m.group(0)), text)
        if assignments:  # never on JSON text: `"HasPassword":true` is a field, not an assignment (MEASURED proof r2)
            text = ASSIGN.sub(
                lambda m: (
                    m.group(0)
                    if m.group(1).lower() in ("true", "false", "null")
                    else m.group(0)[: m.start(1) - m.start(0)]
                    + self.placeholder(m.group(1))
                ),
                text,
            )
        return text

    def url(self, url: str, sensitive: Iterable[str]) -> str:
        """A URL with sensitive query values and remembered secrets replaced (also used for Location headers)."""
        try:
            p = urllib.parse.urlsplit(url)
        except ValueError:
            return self.known(url)
        if not p.query:
            return self.known(url)
        parts = []
        for item in p.query.split("&"):
            k, eq, v = item.partition("=")
            name = urllib.parse.unquote_plus(k)
            if eq and v and _name_match(name, sensitive):
                v = urllib.parse.quote(
                    self.placeholder(urllib.parse.unquote_plus(v)), safe=""
                )
            parts.append(k + eq + v)
        return self.known(
            urllib.parse.urlunsplit(
                (p.scheme, p.netloc, p.path, "&".join(parts), p.fragment)
            )
        )

    def dump(self, has_body_digests: bool) -> JsonObject:
        out = {"placeholders": sorted(self.placeholders)}
        if has_body_digests or self.placeholders:
            out["key_id"] = hashlib.sha256(self.salt).hexdigest()
        return out


def split_set_cookie(value: str) -> list[str]:
    """One Set-Cookie header value into cookies. NSHTTPURLResponse.allHeaderFields joins several with ', '; an Expires
    date also holds ', ', so split only where a comma is followed by NAME= (finding 2)."""
    return [
        c.strip()
        for c in re.split(r",(?=\s*[!#$%&\'*+.^_`|~0-9A-Za-z-]+=)", value)
        if c.strip()
    ]


def redact_set_cookie(value: str, red: Redactor) -> str:
    out = []
    for c in split_set_cookie(value):
        nv, semi, attrs = c.partition(";")
        name, eq, val = nv.partition("=")
        out.append(
            "{}={}{}{}".format(
                name.strip(),
                red.placeholder(val.strip()) if val.strip() else "",
                semi,
                attrs,
            )
            if eq
            else c
        )
    return ", ".join(out)


def check_header_pairs(pairs: object, what: str) -> None:
    if not isinstance(pairs, list) or len(pairs) > MAX_HEADERS:
        raise TapeError(
            what,
            f"{what} headers: a list of at most {MAX_HEADERS:d} [name, value] pairs",
        )
    for item in pairs:
        if not (
            isinstance(item, (list, tuple))
            and len(item) == 2
            and all(isinstance(x, str) for x in item)
        ):
            raise TapeError(what, f"{what} headers must be [name, value] string pairs")
        if (
            not HEADER_NAME.fullmatch(item[0])
            or BAD_HEADER.search(item[1])
            or len(item[1]) > MAX_HEADER_VALUE
        ):
            raise TapeError(what, f"bad {what} header")


def stored_response_headers(
    pairs: list[list[str] | tuple[str, str]], red: Redactor, sensitive: Iterable[str]
) -> list[list[str]]:
    """Hop-by-hop and encoding headers dropped (the body is stored decoded); cookies, credential headers and URLs in
    Location/Link/Refresh redacted. Refuses CR/LF/NUL, bad names, too many or too long."""
    check_header_pairs(pairs or [], "response")
    out = []
    for k, v in pairs or []:
        lk = k.lower()
        if lk in DROPPED_RESPONSE_HEADERS:
            continue
        if lk == "set-cookie":
            v = redact_set_cookie(v, red)
        elif SECRET_HEADER.match(lk):
            scheme, sp, rest = v.partition(" ")
            v = (
                f"{scheme} {red.placeholder(rest)}"
                if sp and rest and len(scheme) < 24
                else red.placeholder(v)
            )
        elif lk in URL_HEADERS:
            v = (
                red.shapes(red.url(v, sensitive))
                if lk in ("location", "content-location")
                else red.shapes(red.known(v))
            )
        else:
            v = red.shapes(red.known(v))
        out.append([k, v])
    return out


NON_STRING_PLACEHOLDER = "frostline-redacted"


def _credential_field(key: str, value: object) -> bool:
    # Authentication status and credential counts are app metadata, including in the Jellyfin device proof.
    name = key.lower()
    if type(value) is bool and name in ("haspassword", "hasconfiguredpassword"):
        return False
    if type(value) is int and name == "secret_count":
        return False
    return bool(SECRET_KEY.search(key))


def _walk_values(
    doc: JsonValue,
    visit: Callable[[list[str], JsonValue, bool], None],
    fields: Iterable[str] = (),
) -> None:
    """Visit every JSON leaf. Sensitive keys and configured paths also cover their descendants."""
    stack = [(doc, [], False)]
    while stack:
        node, path, hot = stack.pop()
        hot = hot or any(_path_match(path, f) for f in fields)
        if isinstance(node, dict):
            for k, v in node.items():
                stack.append((v, path + [k], hot or _credential_field(k, v)))
        elif isinstance(node, list):
            for i, v in enumerate(node):
                stack.append((v, path + [str(i)], hot))
        else:
            visit(path, node, hot)


def _path_match(path: list[str], pattern: str) -> bool:
    pp = pattern.split(".")
    return len(pp) == len(path) and all(
        a == "*" or a == b for a, b in zip(pp, path, strict=False)
    )


def redact_body(
    body: bytes, content_type: str, red: Redactor, fields: Iterable[str] = ()
) -> tuple[bytes, bool]:
    """Redact JSON values at credential keys or configured paths, or strings containing learned secrets or token shapes.
    Keep the original encoding where possible. Non-string credential leaves use a fixed marker."""
    if not body:
        return body, True
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return body, False  # binary: stored as is, the scanner judges it
    doc = None
    if _media(content_type).endswith("json") or text.lstrip().startswith(("{", "[")):
        try:
            doc = strict_json(text)
        except ValueError:
            doc = None
    if doc is None:
        return red.shapes(red.known(text)).encode("utf-8"), True
    string_changes = {}
    changes = {}

    def visit(path: list[str], value: JsonValue, hot: bool) -> None:
        if isinstance(value, str):
            if not value or value in red.placeholders:
                return
            new = (
                red.placeholder(value)
                if hot
                else red.shapes(red.known(value), assignments=False)
            )
            if new != value:
                string_changes[value] = new
                changes[tuple(path)] = new
        elif hot and value is not None:
            changes[tuple(path)] = NON_STRING_PLACEHOLDER

    _walk_values(doc, visit, fields)
    if not changes:
        return body, True

    if NON_STRING_PLACEHOLDER not in changes.values():
        out = text
        for old in sorted(string_changes, key=len, reverse=True):
            for ascii_only in (False, True):
                enc_old = json.dumps(old, ensure_ascii=ascii_only)[1:-1]
                out = out.replace(
                    enc_old,
                    json.dumps(string_changes[old], ensure_ascii=ascii_only)[1:-1],
                )
        try:
            got = strict_json(out)
            if _json_shape(got) == _json_shape(doc):
                left = []
                _walk_values(
                    got,
                    lambda p, v, h: (
                        left.append(v)
                        if isinstance(v, str) and v in string_changes
                        else None
                    ),
                )
                if not left:
                    return out.encode("utf-8"), True
        except ValueError:
            pass

    # Escaped values or replacements that change a JSON type need a path-aware rewrite.
    out = json.dumps(_substitute(doc, changes), separators=(",", ":"))
    return out.encode("utf-8"), True


def _substitute(
    doc: JsonValue,
    changes: dict[tuple[str, ...], JsonValue],
    path: tuple[str, ...] = (),
) -> JsonValue:
    if isinstance(doc, dict):
        return {k: _substitute(v, changes, path + (k,)) for k, v in doc.items()}
    if isinstance(doc, list):
        return [_substitute(v, changes, path + (str(i),)) for i, v in enumerate(doc)]
    return changes.get(path, doc)


def _json_shape(doc: JsonValue) -> JsonValue:
    """The structure of a JSON document with string values blanked (what redaction may change)."""
    if isinstance(doc, dict):
        return {k: _json_shape(v) for k, v in doc.items()}
    if isinstance(doc, list):
        return [_json_shape(v) for v in doc]
    return "" if isinstance(doc, str) else doc


def scan(
    text: str,
    red: Redactor,
    where: str,
    out: list[JsonObject],
    limit: int = 200,
    assignments: bool = True,
) -> None:
    """Findings (paths and kinds, never values) of credential shapes still in text after redaction."""
    if not text or len(out) >= limit:
        return
    for kind, rx in SHAPES:
        for m in rx.finditer(text):
            if m.group(0) not in red.placeholders and not any(
                p in m.group(0) for p in red.placeholders if len(p) > 8
            ):
                out.append({"where": where, "kind": kind})
                break
    for m in ASSIGN.finditer(text) if assignments else ():
        if m.group(1) not in red.placeholders and m.group(1).lower() not in (
            "true",
            "false",
            "null",
        ):
            out.append({"where": where, "kind": "assignment"})
            break
    for m in OPAQUE.finditer(text):
        v = m.group(0)
        if not (
            re.search("[A-Z]", v) and re.search("[a-z]", v) and re.search("[0-9]", v)
        ):
            continue
        if v not in red.placeholders and not any(
            v in p or p in v for p in red.placeholders if len(p) >= 16
        ):
            out.append({"where": where, "kind": "opaque"})
            break


# ---------- canonical request ----------


def _media(content_type: str) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


def canonical_url(
    url: str,
    match: JsonObject,
    red: Redactor | None = None,
    sensitive: Iterable[str] = (),
) -> str:
    """Lowercase scheme and host, no userinfo, no default port, no fragment; query parameters sorted (encoders such as
    Swift's URLComponents from a dictionary vary the order per launch, as they vary JSON key order). Sensitive query values
    become placeholders (exact match on the placeholder); a relaxation may drop names or match clock values by name."""
    if not isinstance(url, str) or len(url) > MAX_URL:
        raise TapeError("url", f"URL missing or longer than {MAX_URL:d}")
    try:
        p = urllib.parse.urlsplit(url)
        port = p.port
    except ValueError as e:
        raise TapeError("url", "unparseable URL") from e
    scheme = p.scheme.lower()
    if scheme not in ("http", "https"):
        raise TapeError("url", "only http and https URLs")
    host = (p.hostname or "").lower()
    if not host or BAD_HEADER.search(host):
        raise TapeError("url", "URL without a host")
    if ":" in host:
        host = f"[{host}]"
    if port is not None and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        host = f"{host}:{port:d}"
    path = p.path or "/"
    if red is not None:
        path = red.known(path)
    pairs = []
    for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True):
        if _name_match(k, match["ignore_query"]):
            continue
        if red is not None and v and _name_match(k, sensitive):
            v = red.placeholder(v)
        elif red is not None:
            v = red.known(v)
        if ("iso8601" in match["time_query_values"] and ISO8601.fullmatch(v)) or (
            "epoch" in match["time_query_values"] and EPOCH.fullmatch(v)
        ):
            v = "_time_"
        pairs.append((k, v))
    pairs.sort()
    query = urllib.parse.urlencode(pairs, quote_via=urllib.parse.quote, safe="-._~")
    return "{}://{}{}{}".format(scheme, host, path, ("?" + query) if query else "")


def _drop_path(obj: object, parts: list[str]) -> None:
    stack = [(obj, parts)]
    while stack:
        node, ps = stack.pop()
        if not ps:
            continue
        head, rest = ps[0], ps[1:]
        if isinstance(node, dict):
            if head == "*":
                stack.extend((v, rest) for v in node.values())
            elif not rest:
                node.pop(head, None)
            elif head in node:
                stack.append((node[head], rest))
        elif isinstance(node, list):
            if head == "*":
                if rest:
                    stack.extend((v, rest) for v in node)
                else:
                    node.clear()
            elif head.isdigit() and int(head) < len(node):
                if rest:
                    stack.append((node[int(head)], rest))
                else:
                    node[int(head)] = None


def body_digest(body: bytes, content_type: str, match: JsonObject, salt: bytes) -> str:
    """Digest of a request body, keyed with the private replay key. A JSON body (by its Content-Type; with no Content-Type only when
    the tape opted into json_without_content_type) is hashed as canonical JSON, so key order does not matter (MEASURED:
    Swift's JSONEncoder orders keys per process); duplicate keys, NaN and too-deep bodies hash raw. Anything else: raw."""
    if not body:
        return "-"
    ct = _media(content_type)
    is_json = (
        ct == "application/json"
        or ct.endswith("+json")
        or (
            not ct
            and match["json_without_content_type"]
            and body.lstrip()[:1] in (b"{", b"[")
        )
    )
    if is_json:
        try:
            doc = strict_json(body)
        except (UnicodeDecodeError, ValueError):
            doc = None
        if doc is not None:
            for f in match["ignore_body_fields"]:
                _drop_path(doc, f.split("."))
            canon = json.dumps(
                doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
            return "json:" + hmac.new(salt, canon, hashlib.sha256).hexdigest()
    if match["ignore_body_fields"] and ct == "application/x-www-form-urlencoded":
        try:
            pairs = urllib.parse.parse_qsl(body.decode("ascii"), keep_blank_values=True)
        except UnicodeDecodeError:
            pairs = None
        if pairs is not None:
            pairs = sorted(
                (k, v)
                for k, v in pairs
                if not _name_match(k, match["ignore_body_fields"])
            )
            return (
                "form:"
                + hmac.new(
                    salt, urllib.parse.urlencode(pairs).encode(), hashlib.sha256
                ).hexdigest()
            )
    return hmac.new(salt, body, hashlib.sha256).hexdigest()


def _lower_headers(headers: object) -> dict[str, str]:
    if not isinstance(headers, dict) or len(headers) > MAX_HEADERS:
        raise TapeError(
            "request", f"request headers: an object of at most {MAX_HEADERS:d}"
        )
    out = {}
    for k, v in headers.items():
        if (
            not isinstance(k, str)
            or not isinstance(v, str)
            or not HEADER_NAME.fullmatch(k)
            or BAD_HEADER.search(v)
            or len(v) > MAX_HEADER_VALUE
        ):
            raise TapeError("request", "bad request header")
        out[k.lower()] = v
    return out


def compose_key(method: str, url: str, mh: dict[str, str], ct: str, digest: str) -> str:
    hs = ",".join(f"{k}={mh[k]}" for k in sorted(mh))
    return SEP.join([method, url, hs, _media(ct) if ct else "", digest])


def split_key(key: str) -> dict[str, str]:
    method, url, hs, ct, digest = key.split(SEP)
    p = urllib.parse.urlsplit(url)
    return {
        "method": method,
        "origin_path": f"{p.scheme}://{p.netloc}{p.path}",
        "query": p.query,
        "headers": hs,
        "content_type": ct,
        "body": digest,
    }


class Request:
    """A request as the broker sees it, after redaction: what the key is made of and what may be stored."""

    def __init__(self, rq: object, policy: JsonObject, red: Redactor) -> None:
        if (
            not isinstance(rq, dict)
            or not isinstance(rq.get("method"), str)
            or not isinstance(rq.get("url"), str)
        ):
            raise TapeError("frame", "a frame needs request.method and request.url")
        self.method = rq["method"].upper()
        if not re.fullmatch(r"[A-Z]{1,16}", self.method):
            raise TapeError("frame", "bad method")
        self.raw_url = rq["url"]
        body = _b64(rq.get("body_b64", ""), "request body")
        if len(body) > MAX_BODY:
            raise TapeError("body-too-large", f"request body over {MAX_BODY:d} bytes")
        h = _lower_headers(rq.get("headers") or {})
        match, sens = policy["match"], policy["redact"]["sensitive_query"]
        self.url = canonical_url(rq["url"], match, red, sens)
        self.content_type = h.get("content-type", "")[:256]
        self.matched = {
            k: (
                red.placeholder(h[k].strip())
                if SECRET_HEADER.match(k)
                else red.known(h[k].strip())
            )
            for k in match["match_headers"]
            if k in h
        }
        if body and red.secrets:
            try:
                body = red.known(body.decode("utf-8")).encode("utf-8")
            except UnicodeDecodeError:
                pass
        self.body_len = len(body)
        self.digest = body_digest(body, self.content_type, match, red.salt)
        self.key = compose_key(
            self.method, self.url, self.matched, self.content_type, self.digest
        )

    def stored(self) -> JsonObject:
        hs = dict(self.matched)
        if self.content_type:
            hs["content-type"] = self.content_type
        return {
            "method": self.method,
            "url": self.url,
            "headers": hs,
            "content_type": self.content_type,
            "body_digest": self.digest,
            "body_len": self.body_len,
        }


# ---------- tape folder and file ----------


def tape_path(tapes_dir: StrPath, name: str) -> str:
    if not NAME_RE.fullmatch(name or "") or name in (".", ".."):
        raise TapeError("name", "tape name must match [A-Za-z0-9._-]{1,64}")
    return os.path.join(tapes_dir, name + ".tape.json")


def _check_parent(st: os.stat_result, comp: str) -> None:
    sticky_root = st.st_uid == 0 and st.st_mode & stat.S_ISVTX
    if st.st_uid not in (0, os.getuid()):
        raise TapeError(
            "unsafe", f"folder {comp} on the tape path belongs to another user"
        )
    if st.st_mode & stat.S_IWOTH and not sticky_root:
        raise TapeError(
            "unsafe", f"folder {comp} on the tape path is writable by everyone"
        )


def open_dir(
    path: StrPath,
    create: bool = False,
    final_mode: int = 0o700,
    final_owned: bool = True,
) -> int:
    """An fd of an absolute folder, walked one component at a time from / with O_NOFOLLOW (finding 7): no component may
    be a link; each must belong to root or the caller and not be world-writable (a root-owned sticky folder such as /tmp
    is fine). The final folder must be the caller's with no group/other bits beyond final_mode; missing components are
    created as the caller's, mode final_mode, when create is set."""
    path = os.path.abspath(path)
    parts = [p for p in path.split("/") if p]
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open("/", flags)
    try:
        for i, comp in enumerate(parts):
            last = i == len(parts) - 1
            try:
                nfd = os.open(comp, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise TapeError(
                        "missing",
                        "no folder {}".format("/".join([""] + parts[: i + 1])),
                    ) from None
                try:
                    os.mkdir(comp, final_mode, dir_fd=fd)
                except FileExistsError:
                    pass
                nfd = os.open(comp, flags, dir_fd=fd)
                os.fchmod(nfd, final_mode)
            except (NotADirectoryError, OSError) as e:
                if isinstance(e, TapeError):
                    raise
                raise TapeError(
                    "unsafe", f"path component {comp} is a link or not a folder"
                ) from e
            os.close(fd)
            fd = nfd
            st = os.fstat(fd)
            if last and final_owned:
                if st.st_uid != os.getuid():
                    raise TapeError("unsafe", f"folder {path} is not yours")
                if stat.S_IMODE(st.st_mode) & ~final_mode & 0o777:
                    raise TapeError(
                        "unsafe",
                        f"folder {path} is mode {stat.S_IMODE(st.st_mode):o}; run chmod {final_mode:o} on it",
                    )
            else:
                _check_parent(st, comp)
        return fd
    except BaseException:
        os.close(fd)
        raise


def write_private(dfd: int, leaf: str, data: bytes) -> None:
    """Atomic write of bytes as leaf in the folder dfd: mode 0600 whatever the umask, never through a link."""
    tmp = f".{leaf}.{secrets.token_hex(6)}.tmp"
    fd = os.open(
        tmp,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=dfd,
    )
    try:
        os.fchmod(fd, 0o600)
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view) :]
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(tmp, leaf, src_dir_fd=dfd, dst_dir_fd=dfd)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(tmp, dir_fd=dfd)
        except OSError:
            pass
        raise


TAPE_KEY_FORMAT = "frostline-net-tape-key"


def _check_replay_key(key_id: str, key: object) -> None:
    if (
        not isinstance(key, bytes)
        or len(key) != 32
        or hashlib.sha256(key).hexdigest() != key_id
    ):
        raise TapeError("replay-key", "tape requires its matching private replay key")


def save_tape(path: StrPath, tape: JsonObject, *, key: bytes | None = None) -> None:
    d, leaf = os.path.split(os.path.abspath(path))
    dfd = open_dir(d, create=True)
    try:
        key_id = tape["redaction"].get("key_id")
        if key_id is not None:
            _check_replay_key(key_id, key)
            assert key is not None
            doc = {
                "format": TAPE_KEY_FORMAT,
                "key_b64": base64.b64encode(key).decode("ascii"),
            }
            # Publish the key first under its own fingerprint. A failed tape replacement leaves the old pair usable.
            write_private(dfd, key_id + ".replay.key", json.dumps(doc).encode("ascii"))
        write_private(
            dfd,
            leaf,
            (
                json.dumps(
                    tape, ensure_ascii=False, separators=(",", ":"), sort_keys=True
                )
                + "\n"
            ).encode("utf-8"),
        )
    finally:
        os.close(dfd)


def load_tape(path: StrPath) -> tuple[JsonObject, str]:
    """Read and validate a tape. Returns (tape, sha256 of the file)."""
    d, leaf = os.path.split(os.path.abspath(path))
    try:
        dfd = open_dir(d, create=False)
    except TapeError as e:
        if e.code == "missing":
            raise TapeError("missing", f"no tape at {path}") from e
        raise
    try:
        try:
            fd = os.open(
                leaf,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                dir_fd=dfd,
            )
        except FileNotFoundError as e:
            raise TapeError("missing", f"no tape at {path}") from e
        except OSError as e:
            raise TapeError(
                "unsafe", f"tape is not a regular file ({e.__class__.__name__})"
            ) from e
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise TapeError("unsafe", "tape is not a regular file")
            if st.st_size > MAX_TAPE_FILE:
                raise TapeError(
                    "too-large", f"tape is larger than {MAX_TAPE_FILE:d} bytes"
                )
            raw = f.read(MAX_TAPE_FILE + 1)
    finally:
        os.close(dfd)
    try:
        tape = strict_json(raw)
    except (UnicodeDecodeError, ValueError) as e:
        raise TapeError(
            "format", "tape is not JSON (or nests too deep, or repeats a key)"
        ) from e
    validate_tape(tape)
    assert isinstance(tape, dict)
    return tape, hashlib.sha256(raw).hexdigest()


def _load_replay_key(path: StrPath, key_id: str) -> bytes:
    dfd = open_dir(os.path.dirname(os.path.abspath(path)), create=False)
    try:
        try:
            fd = os.open(
                key_id + ".replay.key",
                os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                dir_fd=dfd,
            )
        except FileNotFoundError as e:
            raise TapeError(
                "replay-key", "tape requires its matching private replay key"
            ) from e
        except OSError as e:
            raise TapeError("replay-key", "cannot open the private replay key") from e
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_uid != os.getuid()
                or stat.S_IMODE(st.st_mode) != 0o600
            ):
                raise TapeError(
                    "replay-key",
                    "private replay key must be a caller-owned mode-0600 regular file",
                )
            raw = f.read(513)
    finally:
        os.close(dfd)
    try:
        doc = strict_json(raw) if len(raw) <= 512 else None
        if not isinstance(doc, dict) or doc.get("format") != TAPE_KEY_FORMAT:
            raise ValueError("key file format")
        key = _b64(doc.get("key_b64"), "replay key")
    except (UnicodeDecodeError, ValueError, TapeError) as e:
        raise TapeError("replay-key", "invalid private replay key") from e
    _check_replay_key(key_id, key)
    return key


def _b64(s: object, what: str) -> bytes:
    if not isinstance(s, str):
        raise TapeError("format", f"{what} must be base64 text")
    if len(s) > (MAX_BODY * 4 // 3 + 8):
        raise TapeError("body-too-large", f"{what} over {MAX_BODY:d} bytes")
    try:
        return base64.b64decode(s, validate=True)
    except (binascii.Error, ValueError) as e:
        raise TapeError("format", f"{what} is not base64") from e


def _int(v: object, lo: int, hi: int) -> TypeGuard[int]:
    return type(v) is int and lo <= v <= hi


def validate_tape(tape: object) -> None:
    """Every field a replay reads is checked here, so no hostile tape reaches the replayer (finding 6)."""
    if (
        not isinstance(tape, dict)
        or tape.get("format") != TAPE_FORMAT
        or tape.get("version") != TAPE_VERSION
    ):
        raise TapeError("format", f"not a {TAPE_FORMAT} v{TAPE_VERSION:d} tape")
    tape["match"] = match = load_match(tape.get("match"))
    rd = tape.get("redaction")
    if (
        not isinstance(rd, dict)
        or not isinstance(rd.get("placeholders"), list)
        or len(rd["placeholders"]) > MAX_SECRETS * 4
        or not all(isinstance(p, str) and len(p) <= 8192 for p in rd["placeholders"])
    ):
        raise TapeError("format", "redaction header")
    key_id = rd.get("key_id")
    legacy = "salt_b64" in rd
    if legacy and (
        key_id is not None or len(_b64(rd["salt_b64"], "redaction salt")) != 32
    ):
        raise TapeError("format", "redaction salt")
    if "key_id" in rd and (
        not isinstance(key_id, str) or not re.fullmatch(r"[0-9a-f]{64}", key_id)
    ):
        raise TapeError("format", "redaction key fingerprint")
    needs_key = legacy or key_id is not None
    if not needs_key and rd["placeholders"]:
        raise TapeError("format", "redaction key fingerprint required for placeholders")
    tape["redact"] = load_redact(tape.get("redact"))
    entries = tape.get("entries")
    if not isinstance(entries, list) or len(entries) > MAX_ENTRIES:
        raise TapeError("format", f"entries must be a list of at most {MAX_ENTRIES:d}")
    total, seqs = 0, set()
    for i, e in enumerate(entries):
        if (
            not isinstance(e, dict)
            or not isinstance(e.get("request"), dict)
            or not isinstance(e.get("key"), str)
        ):
            raise TapeError("format", f"entry {i:d} is malformed")
        if not _int(e.get("seq"), 0, MAX_ENTRIES - 1) or e["seq"] in seqs:
            raise TapeError("format", f"entry {i:d} seq")
        seqs.add(e["seq"])
        rq = e["request"]
        if not isinstance(rq.get("method"), str) or not re.fullmatch(
            r"[A-Z]{1,16}", rq["method"]
        ):
            raise TapeError("format", f"entry {i:d} method")
        if (
            not isinstance(rq.get("url"), str)
            or len(rq["url"]) > MAX_URL
            or canonical_url(rq["url"], match) != rq["url"]
        ):
            raise TapeError("format", f"entry {i:d} url is not canonical")
        hs = rq.get("headers")
        if (
            not isinstance(hs, dict)
            or len(hs) > MAX_HEADERS
            or not all(
                isinstance(k, str)
                and isinstance(v, str)
                and HEADER_NAME.fullmatch(k)
                and not BAD_HEADER.search(v)
                and len(v) <= MAX_HEADER_VALUE
                for k, v in hs.items()
            )
        ):
            raise TapeError("format", f"entry {i:d} request headers")
        ct, digest = rq.get("content_type", ""), rq.get("body_digest")
        if (
            not isinstance(ct, str)
            or len(ct) > 256
            or not isinstance(digest, str)
            or not re.fullmatch(r"-|(json:|form:)?[0-9a-f]{64}", digest)
            or not _int(rq.get("body_len"), 0, MAX_BODY)
        ):
            raise TapeError("format", f"entry {i:d} request body fields")
        if not needs_key and digest != "-":
            raise TapeError(
                "format", "redaction key fingerprint required for request body"
            )
        mh = {k: hs[k] for k in match["match_headers"] if k in hs}
        if e["key"] != compose_key(rq["method"], rq["url"], mh, ct, digest):
            raise TapeError(
                "format", f"entry {i:d} key does not match its stored request"
            )
        t = e.get("timing", {})
        if not isinstance(t, dict) or not all(
            k in ("start_ms", "ttfb_ms", "total_ms") and _int(v, 0, MAX_DELAY_MS * 1000)
            for k, v in t.items()
        ):
            raise TapeError("format", f"entry {i:d} timing")
        kinds = [k for k in ("response", "error", "unsupported") if k in e]
        if len(kinds) != 1:
            raise TapeError(
                "format",
                f"entry {i:d} needs exactly one of response, error, unsupported",
            )
        if "response" in e:
            resp = e["response"]
            if not isinstance(resp, dict) or not _int(resp.get("status"), 100, 599):
                raise TapeError("format", f"entry {i:d} status")
            check_header_pairs(resp.get("headers", []), "response")
            if "body_b64" in resp:
                n = len(_b64(resp["body_b64"], f"entry {i:d} body"))
                if n > MAX_BODY:
                    raise TapeError(
                        "format", f"entry {i:d} body over {MAX_BODY:d} bytes"
                    )
                total += n
            elif resp.get("body_omitted") not in ("too-large", "tape-full"):
                raise TapeError("format", f"entry {i:d} body")
        elif "error" in e:
            err = e["error"]
            if not (
                isinstance(err, dict)
                and isinstance(err.get("domain"), str)
                and len(err["domain"]) <= 128
                and _int(err.get("code"), -(1 << 31), (1 << 31) - 1)
            ):
                raise TapeError("format", f"entry {i:d} error")
        elif not (isinstance(e["unsupported"], str) and len(e["unsupported"]) <= 64):
            raise TapeError("format", f"entry {i:d} unsupported")
        if total > MAX_TAPE_BYTES:
            raise TapeError("too-large", f"tape bodies exceed {MAX_TAPE_BYTES:d} bytes")


# ---------- record ----------


class Recorder:
    """Collects exchanges posted by the app, redacted as they arrive. Bounded in entries and in every stored byte; tape()
    sorts by the app's request-start counter so a key's recordings are in the order the app asked for them."""

    def __init__(self, name: str, policy: JsonObject, app: str = "") -> None:
        self.name, self.policy, self.app = name, policy, app
        self.red = Redactor()
        self.entries, self.uncovered, self.around = [], [], []
        self.bytes, self.full, self.omitted, self.unsupported = 0, False, 0, 0
        self.lock = threading.Lock()

    def add(self, frame: JsonObject) -> JsonObject:
        req = Request(frame.get("request"), self.policy, self.red)
        n = frame.get("n")
        entry: JsonObject = {
            "n": n if _int(n, 0, 1 << 62) else 1 << 62,
            "key": req.key,
            "request": req.stored(),
        }
        timing = frame.get("timing")
        if not isinstance(timing, dict):
            timing = {}
        entry["timing"] = {
            k: min(int(timing[k]), MAX_DELAY_MS)
            for k in ("start_ms", "ttfb_ms", "total_ms")
            if isinstance(timing.get(k), (int, float)) and 0 <= timing[k] < 1e12
        }
        resp, err, uns = (
            frame.get("response"),
            frame.get("error"),
            frame.get("unsupported"),
        )
        sens = self.policy["redact"]["sensitive_query"]
        if isinstance(resp, dict):
            status = resp.get("status")
            if not _int(status, 100, 599):
                raise TapeError("frame", "bad status")
            hdrs = stored_response_headers(resp.get("headers") or [], self.red, sens)
            rct = next((v for k, v in hdrs if k.lower() == "content-type"), "")
            stored: JsonObject = {"status": status, "headers": hdrs}
            if "body_omitted" in resp:
                stored["body_omitted"] = "too-large"
                if _int(resp.get("body_len"), 0, 1 << 50):
                    stored["body_len"] = resp["body_len"]
            else:
                rbody = _b64(resp.get("body_b64", ""), "response body")
                rbody, _ = redact_body(
                    rbody, rct, self.red, self.policy["redact"]["response_fields"]
                )
                if len(rbody) > MAX_BODY:
                    stored["body_omitted"] = "too-large"
                else:
                    stored["body_b64"] = base64.b64encode(rbody).decode("ascii")
            entry["response"] = stored
        elif (
            isinstance(err, dict)
            and isinstance(err.get("domain"), str)
            and _int(err.get("code"), -(1 << 31), (1 << 31) - 1)
        ):
            entry["error"] = {"domain": err["domain"][:128], "code": err["code"]}
        elif isinstance(uns, str) and re.fullmatch(r"[a-z0-9-]{1,64}", uns):
            entry["unsupported"] = uns
        else:
            raise TapeError(
                "frame", "a record frame needs a response, an error or unsupported"
            )
        size = len(json.dumps(entry, separators=(",", ":")))
        with self.lock:
            if len(self.entries) >= MAX_ENTRIES:
                self.full = True
                return {"ok": False, "code": "tape-full"}
            if self.bytes + size > MAX_TAPE_BYTES:
                self.full = True
                r = entry.get("response")
                if r is None or "body_b64" not in r:
                    return {"ok": False, "code": "tape-full"}
                r.pop("body_b64")
                r["body_omitted"] = "tape-full"
                size = len(json.dumps(entry, separators=(",", ":")))
                if self.bytes + size > MAX_TAPE_BYTES:
                    return {"ok": False, "code": "tape-full"}
            if "body_omitted" in entry.get("response", {}):
                self.omitted += 1
            if "unsupported" in entry:
                self.unsupported += 1
            self.bytes += size
            self.entries.append(entry)
        return {"ok": True}

    def note(self, kind: str, what: object) -> None:
        """uncovered: what the hook could not record (a body over the cap); around: traffic seen going around the hook
        (a WebSocket or background-session task, a raw socket) -- a warning in the tape header."""
        with self.lock:
            lst = self.uncovered if kind == "uncovered" else self.around
            if (
                len(lst) < MAX_UNCOVERED
                and isinstance(what, str)
                and re.fullmatch(r"[\x20-\x7e]{1,256}", what)
            ):
                lst.append(
                    self.red.shapes(
                        self.red.url(what, self.policy["redact"]["sensitive_query"])
                    )
                )

    def _final_pass(self, entries: list[JsonObject]) -> list[JsonObject]:
        """Secrets learned late (a token first seen after a response that already held it) are replaced everywhere."""
        red = self.red
        out = []
        for e in entries:
            e = json.loads(json.dumps(e))
            r = e.get("response")
            if r:
                r["headers"] = [[k, red.known(v)] for k, v in r["headers"]]
                if "body_b64" in r:
                    raw = base64.b64decode(r["body_b64"])
                    try:
                        new = red.known(raw.decode("utf-8")).encode("utf-8")
                    except UnicodeDecodeError:
                        new = raw
                    if new != raw:
                        r["body_b64"] = base64.b64encode(new).decode("ascii")
            out.append(e)
        return out

    def tape(self) -> JsonObject:
        with self.lock:
            entries = sorted(self.entries, key=lambda e: e["n"])
            out = []
            for seq, e in enumerate(self._final_pass(entries)):
                e.pop("n", None)
                e["seq"] = seq
                out.append(e)
            has_body_digests = any(e["request"]["body_digest"] != "-" for e in out)
            t = {
                "format": TAPE_FORMAT,
                "version": TAPE_VERSION,
                "name": self.name,
                "app": self.app,
                "match": self.policy["match"],
                "redact": self.policy["redact"],
                "redaction": self.red.dump(has_body_digests),
                "entries": out,
                "full": self.full,
                "uncovered": list(self.uncovered),
                "around_hook": list(self.around),
            }
            t["scan"] = tape_scan(t, self.red)
            return t

    def summary(self) -> JsonObject:
        with self.lock:
            return {
                "entries": len(self.entries),
                "bytes": self.bytes,
                "omitted": self.omitted,
                "full": self.full,
                "unsupported": self.unsupported,
                "uncovered": len(self.uncovered),
                "around_hook": list(self.around[:20]),
                "secrets_redacted": len(self.red.secrets),
                "secrets_not_remembered": self.red.dropped,
                "match": self.policy["match"],
                "relaxed": relaxed(self.policy["match"]),
            }


def tape_scan(tape: JsonObject, red: Redactor | None = None) -> JsonObject:
    """{committable, findings}: committable only when nothing credential-shaped is left unredacted (ruling D)."""
    if red is None:
        rd = tape["redaction"]
        red = Redactor(placeholders=rd["placeholders"])
    out = []
    if "salt_b64" in tape["redaction"]:
        out.append({"where": "redaction", "kind": "inline-replay-key"})
    fields = tape["redact"]["response_fields"]
    for e in tape["entries"]:
        where = "{:d} {}".format(e["seq"], e["request"]["url"].split("?", 1)[0][:200])
        scan(e["request"]["url"], red, where + " url", out)
        r = e.get("response") or {}
        for k, v in r.get("headers", []):
            lk = k.lower()
            if lk == "set-cookie":
                for c in split_set_cookie(v):
                    val = c.partition(";")[0].partition("=")[2].strip()
                    if val and val not in red.placeholders:
                        out.append(
                            {"where": where + " header set-cookie", "kind": "cookie"}
                        )
            elif SECRET_HEADER.match(lk):
                tail = v.partition(" ")[2] or v
                if tail not in red.placeholders and v not in red.placeholders:
                    out.append({"where": where + " header " + lk, "kind": "header"})
            else:
                scan(v, red, where + " header " + lk, out)
        if "body_b64" in r:
            raw = base64.b64decode(r["body_b64"])
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                out.append({"where": where + " body", "kind": "binary-unscanned"})
                continue
            try:
                doc = strict_json(text)
            except ValueError:
                doc = None
            scan(
                text, red, where + " body", out, assignments=doc is None
            )  # JSON fields: the walk below
            if doc is not None:

                def visit(
                    path: list[str], value: JsonValue, hot: bool, _w: str = where
                ) -> None:
                    if not hot or value is None or len(out) >= 200:
                        return
                    if not isinstance(value, str) or (
                        value
                        and value != NON_STRING_PLACEHOLDER
                        and value not in red.placeholders
                    ):
                        out.append(
                            {
                                "where": _w + " body " + ".".join(path)[:200],
                                "kind": "credential-field",
                            }
                        )

                _walk_values(doc, visit, fields)
    for what in tape.get("around_hook", []) + tape.get("uncovered", []):
        scan(what, red, "note", out)
    return {"committable": not out, "findings": out[:200]}


# ---------- replay ----------


def _answer_identity(e: JsonObject) -> str:
    if "error" in e:
        return json.dumps(["error", e["error"]], sort_keys=True)
    if "unsupported" in e:
        return json.dumps(["unsupported", e["unsupported"]])
    r = e["response"]
    hs = sorted(
        [k.lower(), v]
        for k, v in r.get("headers", [])
        if not _name_match(k, VOLATILE_RESPONSE_HEADERS)
    )
    return json.dumps(
        [r.get("status"), hs, r.get("body_b64"), r.get("body_omitted")], sort_keys=True
    )


TIMING_RE = re.compile(r"x(\d{1,3}(\.\d{1,3})?)")


class Replayer:
    """Answers requests from a validated tape. Thread-safe; misses kept in order, bounded."""

    def __init__(
        self,
        tape: JsonObject,
        strict: bool = True,
        timing: str = "instant",
        strict_count: bool = False,
        *,
        key: bytes | None = None,
    ) -> None:
        self.tape, self.strict, self.strict_count = tape, strict, strict_count
        self.policy = {"match": tape["match"], "redact": tape["redact"]}
        rd = tape["redaction"]
        if "key_id" in rd:
            _check_replay_key(rd["key_id"], key)
        elif "salt_b64" in rd:  # legacy tapes stay replayable, but may not be exported
            key = base64.b64decode(rd["salt_b64"])
        self.red = Redactor(key, rd["placeholders"])
        m = TIMING_RE.fullmatch(timing or "")
        if timing not in ("instant", "recorded") and not (
            m and 0 < float(m.group(1)) <= MAX_TIMING_FACTOR
        ):
            raise TapeError(
                "timing",
                f"timing is instant, recorded or x<factor> (0 < factor <= {MAX_TIMING_FACTOR:g})",
            )
        self.timing = timing
        self.by_key = {}
        for e in sorted(tape["entries"], key=lambda e: e["seq"]):
            self.by_key.setdefault(e["key"], []).append(e)
        # served again past the end (ruling B): a safe method, or a key recorded 2+ times that always answered the same
        self.same = {
            k
            for k, es in self.by_key.items()
            if len(es) >= 2 and len({_answer_identity(e) for e in es}) == 1
        }
        self.used = {}
        (
            self.misses,
            self.served,
            self.fuzzy,
            self.miss_total,
            self.repeated,
            self.unsupported,
        ) = [], 0, 0, 0, 0, 0
        self.lock = threading.Lock()

    def options(self) -> JsonObject:
        return {
            "strict": self.strict,
            "strict_count": self.strict_count,
            "timing": self.timing,
            "match": self.policy["match"],
            "relaxed": relaxed(self.policy["match"])
            + ([] if self.strict else ["lenient"]),
        }

    def _delay(self, e: JsonObject) -> dict[str, int] | None:
        if self.timing == "instant":
            return None
        t = e.get("timing") or {}
        f = 1.0 if self.timing == "recorded" else float(self.timing[1:])
        ttfb = min(int(t.get("ttfb_ms", 0) * f), MAX_DELAY_MS)
        return {
            "ttfb_ms": ttfb,
            "total_ms": max(ttfb, min(int(t.get("total_ms", 0) * f), MAX_DELAY_MS)),
        }

    def _nearest(self, key: str) -> JsonObject | None:
        want = split_key(key)
        best = None
        for k, es in self.by_key.items():
            have = split_key(k)
            if (
                have["method"] != want["method"]
                or have["origin_path"] != want["origin_path"]
            ):
                continue
            differs = [
                f
                for f in ("query", "headers", "content_type", "body")
                if have[f] != want[f]
            ]
            if best is None or len(differs) < len(best["differs"]):
                best = {
                    "seq": es[0]["seq"],
                    "differs": differs,
                    "body_len": es[0]["request"].get("body_len"),
                }
        return best

    def _miss(
        self,
        method: str,
        url: str | None,
        key: str | None,
        reason: str,
        body_len: int | None = None,
    ) -> JsonObject:
        m = {
            "code": "net.miss",
            "method": method[:16],
            "url": url[:2048] if url else "(unparseable)",
            "reason": reason,
        }
        if body_len is not None:
            m["body_len"] = body_len
        if key:
            near = self._nearest(key)
            if near:
                m["nearest"] = near
        self.miss_total += 1
        if len(self.misses) < MAX_MISSES:
            self.misses.append(m)
        return {"action": "miss", "miss": {k: m[k] for k in ("code", "reason")}}

    def answer(self, frame: JsonObject) -> JsonObject:
        rq = frame.get("request") if isinstance(frame, dict) else None
        with self.lock:
            try:
                req = Request(rq, self.policy, self.red)
            except TapeError as e:
                return self._miss(
                    str((rq or {}).get("method", "?")) if isinstance(rq, dict) else "?",
                    None,
                    None,
                    "body-too-large" if e.code == "body-too-large" else "bad-request",
                )
            key, es, fuzzy = req.key, self.by_key.get(req.key), False
            if not es and not self.strict:
                want = split_key(key)
                cands = [
                    k
                    for k in self.by_key
                    if split_key(k)["method"] == req.method
                    and split_key(k)["origin_path"] == want["origin_path"]
                ]
                if len(cands) == 1:
                    key, es, fuzzy = cands[0], self.by_key[cands[0]], True
                elif len(cands) > 1:
                    return self._miss(req.method, req.url, key, "ambiguous")
            if not es:
                return self._miss(req.method, req.url, key, "unknown", req.body_len)
            i = self.used.get(key, 0)
            repeat = False
            if i >= len(es):
                may = not self.strict or (
                    not self.strict_count
                    and (req.method in SAFE_METHODS or key in self.same)
                )
                if not may:
                    return self._miss(req.method, req.url, key, "exhausted")
                i, repeat = len(es) - 1, True
            e = es[i]
            if "unsupported" in e:
                self.used[key] = i + 1
                self.unsupported += 1
                self._miss(req.method, req.url, key, "unsupported:" + e["unsupported"])
                return {"action": "unsupported", "what": e["unsupported"]}
            if "response" in e and "body_b64" not in e["response"]:
                return self._miss(req.method, req.url, key, "omitted")
            self.used[key] = i + 1
            self.served += 1
            self.repeated += repeat
            self.fuzzy += fuzzy
            if "error" in e:
                out = {
                    "action": "error",
                    "domain": e["error"]["domain"],
                    "code": e["error"]["code"],
                    "seq": e["seq"],
                }
            else:
                r = e["response"]
                out = {
                    "action": "respond",
                    "status": r["status"],
                    "headers": r["headers"],
                    "body_b64": r["body_b64"],
                    "seq": e["seq"],
                }
            d = self._delay(e)
            if d:
                out["delay"] = d
            if fuzzy:
                out["fuzzy"] = True
            return out

    def status(self) -> JsonObject:
        with self.lock:
            unused = sum(
                max(0, len(es) - self.used.get(k, 0)) for k, es in self.by_key.items()
            )
            st = {
                "served": self.served,
                "fuzzy": self.fuzzy,
                "repeated": self.repeated,
                "misses": self.miss_total,
                "unsupported": self.unsupported,
                "unused": unused,
                "miss_list": list(self.misses[:50]),
                "miss_list_truncated": self.miss_total > 50,
            }
        st.update(self.options())
        return st


# ---------- frames and peers ----------


def send_frame(sock: socket.socket, obj: object, limit: int) -> None:
    data = json.dumps(
        obj, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode()
    if len(data) > limit:
        raise TapeError("frame-size", f"reply over {limit:d} bytes")
    sock.sendall(_LEN.pack(len(data)) + data)


def _recv_exact(sock: socket.socket, n: int, deadline: float) -> bytes:
    buf = bytearray(n)
    view = memoryview(buf)
    while view:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("frame deadline")
        sock.settimeout(left)
        got = sock.recv_into(view)
        if not got:
            raise EOFError("short frame")
        view = view[got:]
    return bytes(buf)


def recv_frame(sock: socket.socket, limit: int, deadline: float) -> JsonObject:
    (n,) = _LEN.unpack(_recv_exact(sock, 4, deadline))
    if not 0 < n <= limit:
        raise TapeError("frame-size", f"frame of {n:d} bytes (limit {limit:d})")
    raw = _recv_exact(sock, n, deadline)
    try:
        obj = strict_json(raw)
    except (UnicodeDecodeError, ValueError) as e:
        raise TapeError("json", "frame is not a JSON object") from e
    if not isinstance(obj, dict):
        raise TapeError("json", "frame is not a JSON object")
    return obj


def peer_cred(sock: socket.socket) -> tuple[int, int, int]:
    """(pid, uid, gid) of a unix socket's peer, from the kernel."""
    return _CRED.unpack(
        sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _CRED.size)
    )


def _pidfd_alive(pidfd: int) -> bool:
    p = select.poll()
    p.register(pidfd, select.POLLIN)
    return not p.poll(0)


def read_status_field(pid: int, field: str, proc: str = "/proc") -> str | None:
    try:
        with open(f"{proc}/{pid:d}/status", "rb") as f:
            for line in f:
                k, _, v = line.partition(b":")
                if k == field.encode():
                    return v.strip().decode()
    except OSError:
        return None
    return None


def peer_cgroup(
    sock: socket.socket, proc: str = "/proc"
) -> tuple[int, int, str | None]:
    """(pid, uid, cgroup path) of the peer, the cgroup read while the peer's pidfd says the process is still the one that
    connected (no window for a recycled pid). cgroup None when it cannot be read."""
    pid, uid, _ = peer_cred(sock)
    try:
        pidfd = struct.unpack(
            "=i", sock.getsockopt(socket.SOL_SOCKET, SO_PEERPIDFD, 4)
        )[0]
    except OSError:
        return pid, uid, None
    try:
        try:
            with open(f"{proc}/{pid:d}/cgroup", "rb") as f:
                text = f.read(8192).decode("utf-8", "replace")
        except OSError:
            return pid, uid, None
        if not _pidfd_alive(pidfd):
            return pid, uid, None
    finally:
        os.close(pidfd)
    for line in text.splitlines():
        if line.startswith("0::"):
            return pid, uid, line[3:].strip()
    return pid, uid, None


def cgroup_within(cg: str | None, root: str | None) -> bool:
    return (
        cg is not None
        and root is not None
        and (cg == root or cg.startswith(root.rstrip("/") + "/"))
    )


def own_cgroup() -> str | None:
    with open("/proc/self/cgroup") as f:
        for line in f:
            if line.startswith("0::"):
                return line[3:].strip()
    return None


# ---------- egress lock (ruling C) ----------


def egress_lock_argv(cgroup: str, tools_dir: str | None = None) -> list[str]:
    """The root helper that puts a replaying device on loopback-only egress (frostline_netlock.py through the kit's
    sudo helper; sudo checks the exact kit path, so a tools_dir outside the kit only fails)."""
    tools = tools_dir or os.path.dirname(os.path.abspath(__file__))
    return [
        "sudo",
        "-n",
        "/usr/bin/python3",
        "-B",
        os.path.join(tools, "frostline_mount.py"),
        "net-lock",
        cgroup,
    ]


class EgressLock:
    """Runs the lock helper for the broker's lifetime and feeds its JSON lines into broker.set_egress."""

    def __init__(self, broker: Broker, argv: list[str]) -> None:
        import subprocess

        self.broker = broker
        self.p = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            close_fds=True,
        )
        self.t = threading.Thread(target=self._read, daemon=True)
        self.t.start()

    def _read(self) -> None:
        assert self.p.stdout is not None
        for line in self.p.stdout:
            try:
                msg = strict_json(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                self.broker.set_egress(msg)
        rc = self.p.wait()
        if rc:
            self.broker.set_egress(
                {"locked": False, "error": f"egress lock helper exited {rc:d}"}
            )

    def stop(self, timeout: float = 15) -> None:
        try:
            assert self.p.stdin is not None
            self.p.stdin.close()
        except OSError:
            pass
        self.t.join(timeout)
        if self.p.poll() is None:
            self.p.terminate()


# ---------- broker ----------


class _Listener:
    def __init__(self, path: str, mode: int) -> None:
        self.path = path
        self.sock = socket.socket(
            socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC
        )
        self.sock.bind(path)
        os.chmod(path, mode)
        self.sock.listen(64)
        self.sock.settimeout(0.5)


class Broker:
    """One device's broker: a guest listener and a control listener, each in its own folder (see the module doc)."""

    def __init__(
        self,
        mode: str,
        tape_file: str,
        control_dir: StrPath,
        policy: JsonObject | None = None,
        strict: bool = True,
        timing: str = "instant",
        app: str = "",
        allowed_uids: Iterable[int] = (),
        device_cgroup: str | None = None,
        guest_parent: str = "/tmp",
        require_native: bool = True,
        egress_required: bool | None = None,
        strict_count: bool = False,
        egress_argv: Callable[[str], list[str]] | Literal[False] | None = None,
    ) -> None:
        self.mode, self.tape_file, self.app = mode, tape_file, app
        self.allowed_uids = {os.getuid()} | set(
            allowed_uids or ()
        )  # finding 8: --allow-uid adds to the caller
        self.device_cgroup = device_cgroup
        self.attached = threading.Event()
        if device_cgroup:
            self.attached.set()
        self.require_native = require_native
        self.refused = {}
        self.peer_uids = set()
        self.started = time.time()
        self.stopped = threading.Event()
        self.slots = threading.BoundedSemaphore(MAX_CONNS)
        self.lock = threading.Lock()
        self.egress: JsonObject = {
            "required": mode == "replay"
            if egress_required is None
            else bool(egress_required),
            "locked": False,
            "held": False,
            "blocked": 0,
            "error": None,
        }
        self.egress_argv = (
            egress_argv if egress_argv is not None else egress_lock_argv
        )  # cgroup -> argv, or False
        self.egress_lock = None
        name = (
            os.path.basename(tape_file)[: -len(".tape.json")]
            if tape_file.endswith(".tape.json")
            else tape_file
        )
        if mode == "record":
            self.recorder = Recorder(name, policy or load_policy(), app)
            self.replayer, self.tape_sha256 = None, None
        elif mode == "replay":
            tape, self.tape_sha256 = load_tape(tape_file)
            key_id = tape["redaction"].get("key_id")
            key = _load_replay_key(tape_file, key_id) if key_id is not None else None
            self.replayer = Replayer(
                tape, strict=strict, timing=timing, strict_count=strict_count, key=key
            )
            self.recorder = None
        else:
            raise TapeError("mode", "mode is record or replay")
        # control: a host-owned 0700 folder of the caller's (created if missing)
        self.control_dir = os.path.abspath(control_dir)
        cfd = open_dir(self.control_dir, create=True, final_mode=0o700)
        os.close(cfd)
        # guest: a fresh folder (never an existing one), mode 0711: others may reach the socket, not list or write here
        gpfd = open_dir(
            guest_parent, create=False, final_owned=False
        )  # every component checked as a parent
        try:
            leaf = f"fl-net-{secrets.token_hex(5)}"
            os.mkdir(leaf, 0o711, dir_fd=gpfd)
            gfd = os.open(
                leaf,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=gpfd,
            )
            os.fchmod(gfd, 0o711)
            os.close(gfd)
        finally:
            os.close(gpfd)
        self.guest_dir = os.path.join(os.path.abspath(guest_parent), leaf)
        for p in (
            os.path.join(self.control_dir, "control.sock"),
            os.path.join(self.guest_dir, "net.sock"),
        ):
            if len(os.fsencode(p)) > 107:
                raise TapeError("path", f"socket path {p} is longer than 107 bytes")
        try:
            os.unlink(os.path.join(self.control_dir, "control.sock"))
        except FileNotFoundError:
            pass
        self.control = _Listener(os.path.join(self.control_dir, "control.sock"), 0o600)
        self.guest = _Listener(os.path.join(self.guest_dir, "net.sock"), 0o666)
        self.threads = []

    # -- identity
    def _refuse(self, why: str) -> None:
        with self.lock:
            self.refused[why] = self.refused.get(why, 0) + 1

    def admit_guest(self, conn: socket.socket, deadline: float) -> str | None:
        """None when the peer is a process of this device (allowed uid, inside the device cgroup), else a reason."""
        pid, uid, cg = peer_cgroup(conn)
        with self.lock:
            self.peer_uids.add(uid)
        if uid not in self.allowed_uids:
            return "peer-uid"
        if not self.attached.wait(
            max(0.0, min(ATTACH_WAIT, deadline - time.monotonic()))
        ):
            return "not-attached"
        if not cgroup_within(cg, self.device_cgroup):
            return "peer-device"
        return None

    def admit_control(self, conn: socket.socket) -> str | None:
        pid, uid, _ = peer_cred(conn)
        if uid != os.getuid() or pid <= 0:
            return "peer-uid"
        if self.require_native and read_status_field(pid, "NoNewPrivs") != "0":
            return "peer-guarded"  # a Landlocked device process (same uid on a solo box) never reaches control
        return None

    # -- service
    def _guest_conn(self, conn: socket.socket) -> None:
        try:
            deadline = time.monotonic() + CONN_DEADLINE
            why = self.admit_guest(conn, deadline + ATTACH_WAIT)
            if why:
                self._refuse(why)
                return
            frame = recv_frame(conn, MAX_FRAME, time.monotonic() + CONN_DEADLINE)
            send_frame(conn, self.guest_op(frame), MAX_REPLY)
        except TapeError as e:
            self._refuse(e.code)
            try:
                send_frame(conn, {"ok": False, "code": e.code}, MAX_REPLY)
            except (OSError, TapeError):
                pass
        except (OSError, EOFError, TimeoutError, struct.error):
            self._refuse("io")
        finally:
            conn.close()
            self.slots.release()

    def guest_op(self, frame: JsonObject) -> JsonObject:
        op = frame.get("op")
        if self.stopped.is_set():
            return {"ok": False, "code": "stopped"}
        if op == "record" and self.recorder:
            return self.recorder.add(frame)
        if op == "replay" and self.replayer:
            return self.replayer.answer(frame)
        if op in ("uncovered", "around"):
            if self.recorder:
                self.recorder.note(op, frame.get("what"))
            elif op == "around":
                with self.lock:
                    self.egress["around"] = self.egress.get("around", 0) + 1
            return {"ok": True}
        return {"ok": False, "code": "op"}

    def _control_conn(self, conn: socket.socket) -> None:
        try:
            why = self.admit_control(conn)
            if why:
                self._refuse("control-" + why)
                return
            frame = recv_frame(conn, MAX_CONTROL_FRAME, time.monotonic() + 10)
            op = frame.get("op")
            if op == "status":
                out = self.status()
            elif op == "attach":
                out = self.attach(frame.get("cgroup"))
            elif op == "egress":
                out = self.set_egress(frame)
            elif op == "stop":
                out = self.finish()
                threading.Thread(target=self.shutdown, daemon=True).start()
            else:
                out = {"ok": False, "code": "op"}
            send_frame(conn, out, MAX_REPLY)
        except TapeError as e:
            try:
                send_frame(
                    conn, {"ok": False, "code": e.code, "error": str(e)}, MAX_REPLY
                )
            except (OSError, TapeError):
                pass
        except (OSError, EOFError, TimeoutError, struct.error):
            pass
        finally:
            conn.close()

    def _accept(
        self, lst: _Listener, handler: Callable[[socket.socket], None], bounded: bool
    ) -> None:
        while not self._done:
            try:
                conn, _ = lst.sock.accept()
            except TimeoutError:
                if self._done:
                    return
                continue
            except OSError:
                return
            if bounded and not self.slots.acquire(blocking=False):
                self._refuse("busy")
                conn.close()
                continue
            threading.Thread(target=handler, args=(conn,), daemon=True).start()

    _done = False

    def _lock_egress(self) -> None:
        if (
            self.mode == "replay"
            and self.egress["required"]
            and self.egress_argv is not False
            and self.egress_lock is None
            and self.device_cgroup
        ):
            try:
                self.egress_lock = EgressLock(
                    self, self.egress_argv(self.device_cgroup)
                )
            except OSError as e:
                self.set_egress(
                    {"locked": False, "error": f"egress lock helper: {e.strerror}"}
                )

    def start(self) -> Broker:
        self._lock_egress()
        for lst, h, b in (
            (self.guest, self._guest_conn, True),
            (self.control, self._control_conn, False),
        ):
            t = threading.Thread(target=self._accept, args=(lst, h, b), daemon=True)
            t.start()
            self.threads.append(t)
        return self

    def attach(self, cgroup: object) -> JsonObject:
        """Bind the broker to the device: its app unit's cgroup path (as /proc/PID/cgroup names it)."""
        if (
            not isinstance(cgroup, str)
            or not cgroup.startswith("/")
            or ".." in cgroup.split("/")
            or len(cgroup) > 1024
        ):
            raise TapeError("attach", "cgroup must be an absolute cgroup path")
        if self.device_cgroup and self.device_cgroup != cgroup:
            raise TapeError("attach", "already attached to another cgroup")
        self.device_cgroup = cgroup
        self.attached.set()
        self._lock_egress()
        return {"ok": True, "cgroup": cgroup}

    def set_egress(self, frame: JsonObject) -> JsonObject:
        with self.lock:
            if isinstance(frame.get("locked"), bool):
                self.egress["locked"] = frame["locked"]
                if frame["locked"] and not self.egress["error"]:
                    self.egress["held"] = (
                        True  # the device was on loopback-only egress (until the broker stopped)
                    )
            if _int(frame.get("blocked"), 0, 1 << 62):
                self.egress["blocked"] = max(self.egress["blocked"], frame["blocked"])
            if isinstance(frame.get("error"), str):
                self.egress["error"] = frame["error"][:300]
                self.egress["held"] = False
            if isinstance(frame.get("end"), str) and frame["end"] not in (
                "stdin",
                "SIGTERM",
                "cgroup-gone",
            ):
                self.egress["error"] = "the lock ended early: {}".format(
                    frame["end"][:60]
                )
                self.egress["held"] = False
        return {"ok": True}

    def env(self, dylib: str = "") -> dict[str, str]:
        """What the hook needs, in the app-child form. Nothing here is a secret: a path, a mode and the broker's ids."""
        e = {
            "FROSTLINE_NET_MODE": self.mode,
            "FROSTLINE_NET_SOCKET": self.guest.path,
            "FROSTLINE_NET_BROKER_UID": str(os.getuid()),
            "FROSTLINE_NET_BROKER_PID": str(os.getpid()),
        }
        if dylib:
            e["DYLD_INSERT_LIBRARIES"] = dylib
        return {"FROSTLINE_CHILD_ENV_" + k: v for k, v in e.items()}

    def status(self) -> JsonObject:
        with self.lock:
            st = {
                "mode": self.mode,
                "tape": self.tape_file,
                "refused": dict(self.refused),
                "peer_uids": sorted(u for u in self.peer_uids if u is not None),
                "device_cgroup": self.device_cgroup,
                "guest_socket": self.guest.path,
                "up_s": int(time.time() - self.started),
                "egress": dict(self.egress),
            }
        if self.recorder:
            st.update(self.recorder.summary())
        else:
            st["tape_sha256"] = self.tape_sha256
            assert self.replayer is not None
            st.update(self.replayer.status())
            eg = st["egress"]
            st["uncovered_egress"] = eg["blocked"]
            why = []
            if st["misses"]:
                why.append("misses")
            if eg["blocked"]:
                why.append("uncovered_egress")
            if eg["required"] and not eg["held"]:
                why.append("egress-not-locked")
            st["ok"] = not why
            if why:
                st["not_ok"] = why
        return st

    def finish(self) -> JsonObject:
        """Write the tape (record) and return the summary. Idempotent."""
        with self.lock:
            first = not self.stopped.is_set()
            self.stopped.set()
        out = {}
        if self.egress_lock is not None and first:
            self.egress_lock.stop()  # its last line carries the final blocked count
        if self.recorder and first:
            t = self.recorder.tape()
            save_tape(self.tape_file, t, key=self.recorder.red.salt)
            self._scan = t["scan"]
        st = self.status()
        st.update(out)
        if self.recorder:
            sc = getattr(self, "_scan", {"committable": False, "findings": []})
            st["committable"] = sc["committable"]
            st["scan_findings"] = sc["findings"][:50]
            st["note"] = (
                "credentials are replaced by placeholders at record time; a tape is committable only when the scan "
                "finds nothing left. Keyed replay needs the private .replay.key sidecar. Export refuses tapes "
                "without --allow-net-tape and always refuses the key."
            )
        return st

    def shutdown(self) -> None:
        self._done = True
        self.stopped.set()
        for lst in (self.guest, self.control):
            try:
                lst.sock.close()
            except OSError:
                pass
        for p in (self.guest.path, self.control.path):
            try:
                os.unlink(p)
            except OSError:
                pass
        try:
            os.rmdir(self.guest_dir)
        except OSError:
            pass

    def wait(self) -> None:
        for t in self.threads:
            t.join()


# ---------- control client ----------


def call(
    control_dir: StrPath,
    op: str,
    payload: JsonObject | None = None,
    timeout: float = 15,
    expect_pid: int | None = None,
) -> JsonObject:
    """One control call. The control folder must be ours and 0700 (walked without links), the peer must be our own uid
    and, when known, the broker's pid (finding 9: nothing else can be at that address, and we check anyway)."""
    cfd = open_dir(control_dir, create=False, final_mode=0o700)
    os.close(cfd)
    path = os.path.join(os.path.abspath(control_dir), "control.sock")
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
    try:
        s.settimeout(timeout)
        try:
            s.connect(path)
        except OSError as e:
            raise TapeError(
                "broker-unreachable", f"no broker at {path} ({e.strerror})"
            ) from e
        pid, uid, _ = peer_cred(s)
        if uid != os.getuid() or (expect_pid is not None and pid != expect_pid):
            raise TapeError("peer", "the control socket is not held by our broker")
        send_frame(s, dict(payload or {}, op=op), MAX_CONTROL_FRAME)
        return recv_frame(s, MAX_REPLY, time.monotonic() + timeout)
    finally:
        s.close()


def guest_call(
    path: str,
    frame: JsonObject,
    broker_uid: int,
    broker_pid: int | None = None,
    timeout: float = 30,
) -> JsonObject:
    """The hook's side, in Python (tests and tools): check the broker's identity before sending a byte."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
    try:
        s.settimeout(timeout)
        s.connect(path)
        pid, uid, _ = peer_cred(s)
        if uid != broker_uid or (broker_pid is not None and pid != broker_pid):
            raise TapeError(
                "broker-identity", "the socket is not held by the expected broker"
            )
        send_frame(s, frame, MAX_FRAME)
        return recv_frame(s, MAX_REPLY, time.monotonic() + timeout + ATTACH_WAIT)
    finally:
        s.close()


def main(argv: list[str] | None = None) -> int | None:
    ap = argparse.ArgumentParser(
        prog="frostline_net", description=__doc__.split("\n\n")[0]
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("broker", help="run the broker in the foreground until stop")
    b.add_argument("mode", choices=("record", "replay"))
    b.add_argument("name")
    b.add_argument("--tapes", default=os.path.join(".frostline", "tapes"))
    b.add_argument(
        "--policy",
        help='JSON file {"match": {...}, "redact": {...}} (record only; stored in the tape)',
    )
    b.add_argument("--lenient", action="store_true")
    b.add_argument(
        "--strict-count",
        action="store_true",
        help="no repeats at all, not even GET/HEAD",
    )
    b.add_argument("--timing", default="instant")
    b.add_argument("--app", default="")
    b.add_argument(
        "--control-dir",
        required=True,
        help="host-owned folder (0700, created) for the control socket",
    )
    b.add_argument(
        "--guest-parent",
        default="/tmp",
        help="where the fresh guest-socket folder is made (default /tmp)",
    )
    b.add_argument(
        "--allow-uid",
        type=int,
        action="append",
        default=[],
        help="a Linux uid whose device processes may connect, in addition to yours (repeatable)",
    )
    b.add_argument(
        "--device-cgroup", help="the device app unit cgroup (else: attach later)"
    )
    b.add_argument(
        "--no-egress-lock",
        action="store_true",
        help="replay without the loopback-only egress lock (the result says so and is not ok)",
    )
    b.add_argument(
        "--dylib",
        default="",
        help="app-visible path of the net_tape dylib, for the printed env",
    )
    for name in ("status", "stop", "attach"):
        p = sub.add_parser(name)
        p.add_argument("--control-dir", required=True)
        if name == "attach":
            p.add_argument("--cgroup", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "broker":
            path = tape_path(a.tapes, a.name)
            policy = None
            if a.policy:
                with open(a.policy, "rb") as f:
                    policy = load_policy(strict_json(f.read(1 << 20)))
            srv = Broker(
                a.mode,
                path,
                a.control_dir,
                policy=policy,
                strict=not a.lenient,
                timing=a.timing,
                app=a.app,
                allowed_uids=a.allow_uid,
                device_cgroup=a.device_cgroup,
                guest_parent=a.guest_parent,
                egress_required=False if a.no_egress_lock else None,
                strict_count=a.strict_count,
            )
            env = srv.env(a.dylib)
            cfd = open_dir(srv.control_dir, final_mode=0o700)
            try:
                write_private(
                    cfd,
                    "launch.env",
                    "".join(
                        "{}={}\n".format(*kv) for kv in sorted(env.items())
                    ).encode(),
                )
                write_private(
                    cfd,
                    "broker.json",
                    json.dumps({"pid": os.getpid(), "mode": a.mode}).encode(),
                )
            finally:
                os.close(cfd)
            srv.start()
            print(
                json.dumps(
                    {
                        "ok": True,
                        "mode": a.mode,
                        "tape": path,
                        "tape_sha256": srv.tape_sha256,
                        "env": env,
                        "control_dir": srv.control_dir,
                    }
                ),
                flush=True,
            )
            import signal

            def _term(*_: object) -> None:
                threading.Thread(
                    target=lambda: (srv.finish(), srv.shutdown()), daemon=True
                ).start()

            signal.signal(signal.SIGTERM, _term)
            while not srv._done:
                time.sleep(0.2)
            return 0
        pid = None
        try:
            cfd = open_dir(a.control_dir, final_mode=0o700)
            try:
                fd = os.open(
                    "broker.json",
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
                    dir_fd=cfd,
                )
                with os.fdopen(fd, "rb") as f:
                    receipt = strict_json(f.read(4096))
                    pid = receipt.get("pid") if isinstance(receipt, dict) else None
            finally:
                os.close(cfd)
        except (OSError, ValueError):
            pid = None
        out = call(
            a.control_dir,
            a.cmd,
            {"cgroup": a.cgroup} if a.cmd == "attach" else None,
            expect_pid=pid if isinstance(pid, int) else None,
        )
        print(json.dumps(out, indent=1))
        return 0 if out.get("ok", True) else 1
    except TapeError as e:
        print(json.dumps({"ok": False, "code": e.code, "error": str(e)}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
