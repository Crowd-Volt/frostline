"""The JavaScript of a Maestro flow: runScript, evalScript, and the ${...} of the steps after them.

One flow has one worker, the contained JavaScript worker that Code Mode has (goru-worker/README.md): `output`, `maestro` and what
a script keeps in them live as long as the flow, as in Maestro. The worker opens no file, no socket and no program and has an empty
environment; it gets the script's text and the flow's own variables from here. Each script has SCRIPT_S seconds, the flow's scripts
together CPU_S of processor time and 1 GiB. What comes back is a text, a number, true, false or null, never a list or a map: a step's
keys are the flow file's alone.
"""

import contextlib
import hashlib
import json
import math
import os
import re
import select
import socket
import struct
import subprocess
import time
from pathlib import Path

WORKER = Path(__file__).resolve().with_name("frostline-goru")
PROTOCOL = 2  # the worker's frame protocol (goru-worker/main.go)
LIFE_MS = 1_800_000  # the longest the worker lets itself live
CPU_S = 60
SCRIPT_S = 10.0
START_S = 20.0
SCRIPT_MAX = 256 << 10  # of a script's text
ANSWER_MAX = 20_000  # characters of one value
FRAME_MAX = 1 << 20
SAID_MAX = 50  # lines of console.log that a step's report keeps
NO_HTTP = (
    "http is not available: a flow's script has no network here. Fetch what it needs before the flow starts and hand it over "
    "with -e NAME=VALUE or --env-file"
)
NO_FAKER = "faker is not available here: inputRandomText, inputRandomNumber, inputRandomEmail and inputRandomPersonName type made-up texts"
IMPORT = re.compile(r"\bimport\b")

# The guest's own loop. `eval` is taken from the worker's one-shot getter; a script finds neither it nor the loop's own names. The
# script runs in a function of its own, as Maestro wraps it, and the value of its last expression is the answer.
PRELUDE = r"""(() => {
"use strict";
const boot = __flBoot(), words = JSON.parse(boot.script), real = (0, eval), out = std.err, get = std.in;
const {parse, stringify} = JSON, {defineProperty, setPrototypeOf, keys} = Object, text = String, list = Array.isArray;
const G = globalThis;
const run = real("(function () { return eval(arguments[0]); })");
const give = (name, value) => defineProperty(G, name, {value, writable: true, enumerable: false, configurable: true});
const refuse = (why) => new Proxy(function () {}, {get() { throw new Error(why); }, apply() { throw new Error(why); }});
let said = [];
const show = (v) => { if (typeof v !== "object" || v === null) return text(v); try { return stringify(v); } catch (e) { return text(v); } };
const say = (...v) => { if (said.length < words.said) said.push(v.map(show).join(" ").slice(0, 500)); };
give("console", {log: say, info: say, warn: say, error: say, debug: say});
give("print", say);
give("output", {});
give("maestro", {platform: "ios", copiedText: ""});
give("http", refuse(words.http));
give("faker", refuse(words.faker));
give("json", (t) => parse(t));
give("relativePoint", (x, y) => Math.ceil(x * 100) + "%," + Math.ceil(y * 100) + "%");
setPrototypeOf(G, new Proxy(Object.prototype, {has: () => true}));
// the interpreter's own clock stands still and its chance is the same in every run: both come from the flow's side
const post = (args) => { out.puts("\x00GORU:" + stringify({fn: "flow", args}) + "\x00"); out.flush(); const line = get.getline(); return line === null ? null : parse(line).data; };
const RealDate = Date, now = () => post({clock: true}).now;
defineProperty(RealDate, "now", {value: now, writable: true, configurable: true});
const Now = new Proxy(RealDate, {
  construct: (target, given, as) => Reflect.construct(target, given.length ? given : [now()], as),
  apply: () => text(new RealDate(now())),
});
defineProperty(RealDate.prototype, "constructor", {value: Now, writable: true, enumerable: false, configurable: true});
give("Date", Now);
let [a, b, c, d] = words.seed;
Math.random = () => {
  const t = (a + b | 0) + d | 0;
  d = d + 1 | 0; a = b ^ b >>> 9; b = c + (c << 3) | 0; c = (c << 21 | c >>> 11) + t | 0;
  return (t >>> 0) / 4294967296;
};
for (let i = 0; i < 12; i++) Math.random();
const long = (t) => { if (t.length > words.most) throw new Error("a script's answer is at most " + words.most + " characters"); return t; };
const plain = (v) => {
  switch (typeof v) {
  case "undefined": return {kind: "undefined"};
  case "boolean": return {kind: "value", value: v};
  case "number": return Number.isFinite(v) ? {kind: "value", value: v} : {kind: "number", value: text(v)};
  case "object": if (v === null) return {kind: "value", value: null};
  }
  return {kind: "value", value: long(list(v) || v instanceof RealDate || typeof v !== "object" ? text(v) : show(v))};
};
let given = [], answer = {ready: true};
for (;;) {
  const ask = post(answer);
  if (!ask || ask.end) return;
  for (const name of given) delete G[name];
  given = keys(ask.vars);
  for (const name of given) give(name, ask.vars[name]);
  if (ask.copied !== undefined) G.maestro.copiedText = ask.copied;
  said = [];
  try {
    defineProperty(G, "eval", {configurable: true, get() { delete G.eval; return real; }});
    answer = plain(run('"use strict";' + ask.code));
  } catch (e) {
    delete G.eval;
    let why = "", at = "";
    try { why = e instanceof Error ? e.name + ": " + e.message : show(e); at = text(e && e.stack || ""); } catch (x) { why = "it threw something that cannot be shown"; }
    answer = {kind: "error", value: why.slice(0, 2000), at: at.slice(0, 2000)};
  }
  answer.said = said;
}
})();"""

KEPT = frozenset(
    (
        "output",
        "maestro",
        "http",
        "faker",
        "json",
        "relativePoint",
        "console",
        "print",
        "eval",
        "std",
        "globalThis",
    )
)


class ScriptFailed(Exception):
    pass


class Undefined:
    """What a script answers that has no value."""


UNDEFINED = Undefined()


def _worker() -> int:
    """the kit's worker as an open file, checked against the kit's own sum of it"""
    try:
        fd = os.open(WORKER, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError as error:
        raise ScriptFailed(
            "this kit has no JavaScript worker, so runScript and evalScript cannot run"
        ) from error
    with contextlib.suppress(OSError, IndexError):
        want = WORKER.with_name(WORKER.name + ".sha256").read_text().split()[0]
        with open(fd, "rb", closefd=False) as file:
            if hashlib.file_digest(file, "sha256").hexdigest() == want:
                return fd
    os.close(fd)
    raise ScriptFailed(
        "the kit's JavaScript worker is not the one the kit was made with: frostline doctor"
    )


class Scripts:
    """the scripts of one flow run"""

    def __init__(self) -> None:
        self.proc: subprocess.Popen[bytes] | None = None
        self.sock: socket.socket | None = None
        self.copied: str | None = None
        self.gone = ""

    def start(self) -> None:
        mine, theirs = socket.socketpair()
        fd = -1
        try:
            fd = _worker()
            limits = ["/usr/bin/prlimit", f"--cpu={CPU_S}:{CPU_S}", "--"]
            guard = ["/usr/bin/setpriv", "--no-new-privs", "--pdeathsig", "KILL", "--"]
            clean = [
                "/usr/bin/env",
                "-i",
                "GOMAXPROCS=2",
                "GOMEMLIMIT=384MiB",
                "GODEBUG=containermaxprocs=0,updatemaxprocs=0",
            ]
            words = [
                f"/proc/self/fd/{fd}",
                "run",
                str(LIFE_MS),
                str(CPU_S),
                "4000",
                "flow",
            ]
            self.proc = subprocess.Popen(
                limits + guard + clean + words,
                stdin=theirs.fileno(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                pass_fds=(fd,),
                cwd="/",
                env={},
                start_new_session=True,
            )
        except OSError as error:
            mine.close()
            raise ScriptFailed(
                f"the JavaScript worker did not start: {error.strerror}"
            ) from error
        except ScriptFailed:
            mine.close()
            raise
        finally:
            theirs.close()
            if fd >= 0:
                os.close(fd)
        self.sock = mine
        end = time.monotonic() + START_S
        self._send({"prelude": PRELUDE, "protocol": PROTOCOL}, end)
        boot = json.dumps(
            {
                "said": SAID_MAX,
                "http": NO_HTTP,
                "faker": NO_FAKER,
                "most": ANSWER_MAX,
                "seed": struct.unpack("4i", os.urandom(16)),
            }
        )
        self._send(
            {
                "script": boot,
                "lang": "js",
                "origin_ms": int(time.time() * 1000),
                "wall_ms": 0,
                "out_bytes": 4000,
            },
            end,
        )
        self._receive(end)

    def close(self) -> None:
        proc, sock = self.proc, self.sock
        self.proc = self.sock = None
        if sock is not None:
            sock.close()
        if proc is not None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            proc.wait()
            if proc.stderr is not None:
                proc.stderr.close()

    def evaluate(
        self, code: str, variables: dict[str, object], copied: str = ""
    ) -> tuple[object, list[str]]:
        """the value of CODE's last expression, and what it wrote with console.log"""
        if len(code.encode("utf-8", "surrogatepass")) > SCRIPT_MAX:
            raise ScriptFailed(f"a script is at most {SCRIPT_MAX >> 10} KiB")
        if IMPORT.search(code):
            raise ScriptFailed(
                "import is not available in a flow's script (write the word in pieces inside a string)"
            )
        if self.gone:
            raise ScriptFailed(self.gone)
        if self.sock is None:
            self.start()
        ask: dict[str, object] = {
            "code": code,
            "vars": {
                k: v if v is None or isinstance(v, (str, int, float)) else str(v)
                for k, v in variables.items()
                if k not in KEPT
            },
        }
        if copied != self.copied:
            ask["copied"] = self.copied = copied
        end = time.monotonic() + SCRIPT_S
        self._send(ask, end)
        reply = self._receive(end)
        lines = reply.get("said")
        said: list[str] = [
            clean_line(x)
            for x in (lines if isinstance(lines, list) else [])
            if isinstance(x, str)
        ][:SAID_MAX]
        kind, value = reply.get("kind"), reply.get("value")
        if kind == "error":
            raise ScriptFailed(
                clean_line(str(value))
                + script_line(str(reply.get("at")))
                + (f" (it wrote: {' / '.join(said[-3:])})" if said else "")
            )
        if kind == "undefined":
            return UNDEFINED, said
        if kind == "number":
            return {"Infinity": math.inf, "-Infinity": -math.inf}.get(
                str(value), math.nan
            ), said
        if kind != "value" or not (
            value is None or isinstance(value, (str, bool, int, float))
        ):
            self._lost("the script spoke to the worker itself")
        return value, said

    def _lost(self, why: str) -> None:
        self.close()
        self.gone = f"{why}: the flow's scripts and their output are gone"
        raise ScriptFailed(why)

    def _send(self, value: object, end: float) -> None:
        body = json.dumps(value).encode()
        if self.sock is None:
            raise ScriptFailed("the JavaScript worker is not there")
        try:
            self.sock.settimeout(max(0.01, end - time.monotonic()))
            self.sock.sendall(struct.pack(">I", len(body)) + body)
        except OSError:
            self._ended()

    def _receive(self, end: float) -> dict[str, object]:
        """the guest's next answer, a broker request of the worker's; the time of day it asks for is given on the way"""
        while True:
            body = self._read(struct.unpack(">I", self._read(4, end))[0], end)
            try:
                args = json.loads(body).get("args")
            except (ValueError, AttributeError, RecursionError):
                args = None
            if not isinstance(args, dict):
                self._lost("the JavaScript worker's answer cannot be read")
                return {}
            if args.get("clock") is not True:
                return args
            self._send({"now": int(time.time() * 1000)}, end)

    def _read(self, size: int, end: float) -> bytes:
        if size > FRAME_MAX:
            self._lost("the script's answer is too large")
        data = b""
        while len(data) < size and self.sock is not None:
            left = end - time.monotonic()
            if left <= 0 or not select.select([self.sock], [], [], left)[0]:
                self._lost(f"the script took longer than {SCRIPT_S:.0f} s")
            part = self.sock.recv(size - len(data))
            if not part:
                self._ended()
            data += part
        return data

    def _ended(self) -> None:
        why = ""
        if self.proc is not None and self.proc.stderr is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.proc.wait(2)
                why = clean_line(
                    self.proc.stderr.read(4000).decode("utf-8", "replace")
                )[:300]
        self._lost(
            "the JavaScript worker ended"
            + (f" ({why})" if why else ": out of its time or memory")
        )


def clean_line(text: str) -> str:
    """TEXT of a script for a report and a terminal: one line, no control characters"""
    return "".join(c if c.isprintable() else " " for c in text).strip()


def script_line(stack: str) -> str:
    """where the script failed, by the interpreter's stack: its own code is `<eval>` in `<input>`"""
    found = re.search(r"\(<input>:(\d+)", stack)
    return f" (line {found[1]})" if found else ""
