package main

// Guest capability minimisation (security review finding 7). The pinned QuickJS
// runs with --std because goru's bridge reads std.in and writes std.err. Before
// any Frostline or guest code runs, the worker replaces those bindings with a
// frozen object that exposes only the bridge's three calls, removes os, bjson
// and the code-from-string constructors, and checks every bridge frame: a frame
// for an operation outside the broker allowlist, a malformed frame, a frame with
// a key other than id, fn and args (the host's decoder folds key case, so
// {"fn":"tap","FN":"x"} would reach it as x), or a frame split across writes
// becomes a refused call that ends the run. The check reads the realm's
// intrinsics (JSON, Object.keys, Set, RegExp) as they are when it runs, so it
// holds only while a script has not replaced them: it is a first layer.
//
// That frame check runs in the guest realm and is not the authority (goru
// re-review finding 6): the host decoder runs with goru's strict protocol, so a
// malformed or unknown call fails the run on the host before it is queued, even
// when a guest has subverted this check and catches the error.
//
// The run's script reaches the guest after the prelude (main.go): the lockdown
// keeps the real eval in its own scope and hands it out once. The prelude's
// last line calls __flBoot, which asks the worker for the run (bootOp, sent on
// the raw bridge; the frame check refuses bootOp from an intact realm, but a
// script can subvert that check: the authority is the host, which answers
// bootOp once, ends the run on a second call (bootCall's compare-and-swap) and
// refuses every broker call before that answer (the started gate)), removes
// itself, and installs a getter for eval that removes itself on its first read
// and returns the real eval. The prelude's direct eval of the script is that
// read: the script runs in the prelude's scope, as when it followed the prelude
// in one source, and finds neither eval nor __flBoot. No guest code runs before
// the eval is taken: the script is only text until then.
//
// Error.prepareStackTrace is fixed to undefined: quickjs-ng hands such a function
// the stack's CallSites, and CallSite.getFunction returns the functions on the
// stack, the prelude's boot among them (inert, SEC-3225 N3, but no script needs
// them).
//
// The WASI configuration (no preopens, no environment, no sockets) and the
// worker's process containment remain the boundary; this layer keeps the guest
// surface to what the bridge needs even if a later runtime change grants more.

import (
	"encoding/json"
	"strings"
)

const lockdownTemplate = `(() => {
const input = std.in, error = std.err, allowed = new Set(OPERATIONS), refuse = REFUSE, boot = BOOT, realEval = globalThis.eval;
const frame = /^\x00GORU:([^\x00]*)\x00$/, flush = /^\x00GORU_FLUSH:[0-9]{1,6}\x00$/;
const checked = (text) => {
  text = String(text);
  if (!text.includes("\x00") || flush.test(text)) return text;
  const match = frame.exec(text);
  let call = null;
  try { call = match && JSON.parse(match[1]); } catch (_) { call = null; }
  const valid = call !== null && typeof call === "object" && !Array.isArray(call) && typeof call.fn === "string" &&
    (call.args === undefined || (call.args !== null && typeof call.args === "object" && !Array.isArray(call.args))) &&
    (call.id === undefined || typeof call.id === "string") &&
    Object.keys(call).every((key) => key === "id" || key === "fn" || key === "args");
  if (valid && allowed.has(call.fn)) return text;
  const name = valid ? call.fn : "malformed frame";
  const id = valid && typeof call.id === "string" ? call.id : undefined;
  return "\x00GORU:" + JSON.stringify({id, fn: refuse, args: {fn: name.slice(0, 64)}}) + "\x00";
};
const bridge = Object.freeze({
  in: Object.freeze({getline: () => input.getline()}),
  err: Object.freeze({puts: (text) => error.puts(checked(text)), flush: () => error.flush()}),
});
Object.defineProperty(globalThis, "std", {value: bridge, writable: false, enumerable: false, configurable: false});
for (const name of ["os", "bjson", "scriptArgs", "eval"]) delete globalThis[name];
const blocked = function () { throw new TypeError("code generation from strings is not available"); };
for (const ctor of [Function, (function* () {}).constructor, (async function () {}).constructor,
    (async function* () {}).constructor]) {
  Object.defineProperty(ctor.prototype, "constructor", {value: blocked, writable: false, configurable: false});
}
Object.defineProperty(globalThis, "Function", {value: blocked, writable: false, enumerable: false, configurable: false});
Object.defineProperty(Error, "prepareStackTrace", {value: undefined, writable: false, enumerable: false, configurable: false});
Object.defineProperty(globalThis, "__flBoot", {enumerable: false, configurable: true, value: () => {
  delete globalThis.__flBoot;
  error.puts("\x00GORU:" + JSON.stringify({fn: boot, args: {}}) + "\x00");
  error.flush();
  const line = input.getline();
  const reply = line === null ? null : JSON.parse(line);
  if (reply === null || typeof reply !== "object" || reply.error || reply.data === null || typeof reply.data !== "object") {
    throw new Error(reply && reply.error ? String(reply.error) : "the run did not start");
  }
  Object.defineProperty(globalThis, "eval", {enumerable: false, configurable: true, get() { delete globalThis.eval; return realEval; }});
  return reply.data;
}});
})();`

// guestLockdown returns the lockdown as one line, so guest line numbers are unchanged.
func guestLockdown(operations []string) string {
	ops, _ := json.Marshal(operations)
	refuse, _ := json.Marshal(rejectOp)
	boot, _ := json.Marshal(bootOp)
	code := strings.NewReplacer("OPERATIONS", string(ops), "REFUSE", string(refuse), "BOOT", string(boot)).Replace(lockdownTemplate)
	return strings.Join(strings.Fields(strings.ReplaceAll(code, "\n", " ")), " ")
}
