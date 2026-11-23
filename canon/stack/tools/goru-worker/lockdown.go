package main

// Guest capability minimisation (security review finding 7). The pinned QuickJS
// runs with --std because goru's bridge reads std.in and writes std.err. Before
// any Frostline or guest code runs, the worker replaces those bindings with a
// frozen object that exposes only the bridge's three calls, removes os, bjson
// and the code-from-string constructors, and checks every bridge frame: a frame
// for an operation outside the broker allowlist, a malformed frame or a frame
// split across writes becomes a refused call that ends the run.
//
// That frame check runs in the guest realm and is not the authority (goru
// re-review finding 6): the host decoder runs with goru's strict protocol, so a
// malformed or unknown call fails the run on the host before it is queued, even
// when a guest has subverted this check and catches the error.
//
// The WASI configuration (no preopens, no environment, no sockets) and the
// worker's process containment remain the boundary; this layer keeps the guest
// surface to what the bridge needs even if a later runtime change grants more.

import (
	"encoding/json"
	"strings"
)

const lockdownTemplate = `(() => {
const input = std.in, error = std.err, allowed = new Set(OPERATIONS), refuse = REFUSE;
const frame = /^\x00GORU:([^\x00]*)\x00$/, flush = /^\x00GORU_FLUSH:[0-9]{1,6}\x00$/;
const checked = (text) => {
  text = String(text);
  if (!text.includes("\x00") || flush.test(text)) return text;
  const match = frame.exec(text);
  let call = null;
  try { call = match && JSON.parse(match[1]); } catch (_) { call = null; }
  const valid = call !== null && typeof call === "object" && !Array.isArray(call) && typeof call.fn === "string" &&
    (call.args === undefined || (call.args !== null && typeof call.args === "object" && !Array.isArray(call.args))) &&
    (call.id === undefined || typeof call.id === "string");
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
})();`

// guestLockdown returns the lockdown as one line, so guest line numbers are unchanged.
func guestLockdown(operations []string) string {
	ops, _ := json.Marshal(operations)
	refuse, _ := json.Marshal(rejectOp)
	code := strings.NewReplacer("OPERATIONS", string(ops), "REFUSE", string(refuse)).Replace(lockdownTemplate)
	return strings.Join(strings.Fields(strings.ReplaceAll(code, "\n", " ")), " ")
}
