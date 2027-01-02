// What a review puts around the steps, on the phone's side. d keeps its own methods; an input is only wrapped in a recording.
// Carried over from flow-review's src/play.ts (MIT, Copyright (c) 2026 the flow-review authors). It is plain JavaScript: a TypeScript
// script may hold 512 opening brackets, and the steps need them.
const __phone{{ANY}} = d;
let __busy = false, __n = -1, __name = "", __inside{{ANY}} = null;
const __did{{ANY}} = [], __at{{ANY}} = [], __effect{{ANY}} = [], __plain{{ANY}} = [], __began{{ANY}} = [];
// When each input began: the app's own log has a time in each line, and so what ran belongs to an input.
__did.push = (one{{ANY}}) => { __began.push(Date.now()); return Array.prototype.push.call(__did, one); };
const __places{{ANY}} = {{POINTS}};
const __points{{ANY}} = __places && __places.split(";").map((p{{ANY}}) => p ? p.split(",").map(Number) : null);
// A play for one input ends after it.
const __until = {{UNTIL}}, __enough = {};
const __target = (a{{ANY}}) => typeof a === "string" ? a : a && typeof a === "object" ? String(a.label ?? a.id ?? a.text ?? a.name ?? a.url ?? "") : "";
// The screen's clock stands still while the app gets real time to do its work, then moves one frame at a time. A frame takes a tenth of
// a second or more of real time, so the app keeps up. The end is ten frames in which nothing moved.
const __stepped = (x{{ANY}}, y{{ANY}}) => {
  let moved = false;
  __phone.frame.freeze();
  try {
    __phone.wait({ ms: 150 }); __phone.tap(x, y); __phone.wait({ ms: 700 });
    for (let n = 0, quiet = 0; n < 240 && quiet < (moved ? 10 : 24); n++) {
      const f = __phone.frame.step({ count: 1 });
      if (f.changed) moved = true;
      __phone.wait({ ms: moved ? 25 : 60 });
      quiet = f.changed ? 0 : quiet + 1;
    }
  } finally { __phone.frame.resume(); }
  return moved;
};
const __tap = (...a{{ANY}}) => {
  __n++;
  const point = __points?.[__n], single = !a.some((q{{ANY}}) => q && typeof q === "object" && ("holdMs" in q || "count" in q));
  if (!point || !single) {
    const r = __phone.tap(...a);
    __at[__n] = !single ? null : r?.tap ?? (typeof r?.x === "number" ? [r.x, r.y] : null); // a tap on a name answers tap, one on a place x and y
    __effect[__did.length - 1] = r?.first_effect_ms ?? -1;
    return r;
  }
  // On a busy computer a tap is lost now and then while the clock stands still. The steps go on by one as it comes, and nothing is read of it.
  if (!__stepped(point[0], point[1])) { __plain.push(__did.length - 1); __phone.tap(point[0], point[1]); }
  const expect = a[1]?.expect ?? a[0]?.expect;
  return expect ? __phone.expect(expect) : { ok: true };
};
// What the app wrote down, as it goes: a line "frostline-ran: NAME NAME" says which parts of it ran, and belongs to the input before it.
// A part runs again and again, and the whole answer of a run has one limit: each name is kept where it was heard first, and "..." says that more came than fits.
const __errors{{ANY}} = [], __ran{{ANY}} = [], __heard = new Set();
let __room = {{ROOM}};
const __hear = (name{{ANY}}) => {
  if (!name || __heard.has(name) || 0 > __room) return;
  __heard.add(name); __room -= name.length + 1;
  (__ran[__did.length] ??= []).push(0 > __room ? "..." : name);
};
// A build with its symbols has the line in its JavaScript log. A release build hands it to the system's, which is read after the play: a script
// would see only the end of it.
const __listen = () => {
  try {
    const log{{ANY}} = __phone.logs({ source: "js", sinceLast: true });
    if (log.truncated && __heard.size) { __room = 0; __hear("..."); }
    for (const l of log.lines) {
      const says = String(l.message ?? l.text ?? l.line ?? l), at = says.indexOf("frostline-ran: ");
      if (at >= 0) says.slice(at + 15).split(/\s+/).forEach(__hear);
      else if (l.level === "error" || l.level === "fatal") __errors.push(says.split("\n")[0].slice(0, 300));
    }
  } catch { /* an app without JavaScript has none */ }
};
const __take = (act{{ANY}}) => {
  if (__busy) return act();
  let out{{ANY}}, wrong{{ANY}}, failed = false;
  __busy = true;
  try {
    __phone.record({ layers: true, keep: true, seconds: {{SECONDS}}, during: () => {
      try { out = act(); const then = __inside; __inside = null; then?.(); } catch (e) { failed = true; wrong = e; }
    } });
  } catch (e{{ANY}}) {
    if (e.code !== "still") throw e; // nothing moved: the recording is kept all the same
  } finally { __busy = false; }
  __listen();
  if (failed) throw wrong;
  if (__until !== null && __did.length > __until) throw __enough;
  return out;
};
const __wrap = (thing{{ANY}}, inputs{{ANY}}, inner{{ANY}}) => new Proxy({}, { get(_t, name{{ANY}}) {
  if (inner && typeof name === "string" && name in inner) return inner[name];
  if (inner && ["up", "down", "fork", "on"].includes(name)) throw new Error("A review starts and stops the app itself. Leave out d." + name + ".");
  const v = inner && name === "tap" ? __tap : Reflect.get(thing, name);
  if (typeof v !== "function") return v;
  if (inner && name === "record") return (...a{{ANY}}) => { __busy = true; try { return Reflect.apply(v, thing, a); } finally { __busy = false; } };
  if (!inputs.includes(name)) return (...a{{ANY}}) => Reflect.apply(v, thing, a);
  return (...a{{ANY}}) => __take(() => {
    __did.push({ verb: name, target: __name || (name === "type" ? "" : __target(a[0])) }); __effect.push(-1);
    return Reflect.apply(v, thing, a);
  });
} });
const __d{{ANY}} = __wrap(__phone, {{INPUTS}}, { device: __wrap(__phone.device, {{DEVICE}}, null) });
const __still = () => { try { __phone.wait({ still: true, ms: 400, timeout: 8 }); } catch (e{{ANY}}) { if (e.code !== "timeout" && e.code !== "expectation") throw e; } };
let __flush = () => {};
{{FLOW}}
__still(); __take(() => {});
// Inside, the name d is the wrapped phone whatever the steps call their argument, so no input goes by unrecorded.
const __steps{{ANY}} = ((d{{DTYPE}}){{STYPE}} => (
{{STEPS}}
))(__d);
let __wrong{{ANY}} = null;
try { await __steps(__d); __flush(); } catch (e) { if (e !== __enough) __wrong = { e }; }
const __troubles{{ANY}} = [], __short = __until !== null && __did.length > __until;
if (!__wrong && !__short) { __still(); __take(() => {}); }
if (!__short) {
  try {
    for (const a of fl.snapshot().alerts(5)) {
      if (a.error) __troubles.push({ kind: "error", says: [a.title, ...a.text.items].filter((t, i, all) => t && all.indexOf(t) === i).slice(0, 3).join(". ").slice(0, 300) });
    }
  } catch { /* the app may have ended */ }
  __listen();
  for (const says of __errors) __troubles.push({ kind: "error", says });
}
console.log("{{MARK}}" + JSON.stringify({ short: __short, at: __at, did: __did, effect: __effect, plain: __plain, began: __began, ran: Array.from(__ran, (names{{ANY}}) => (names ?? []).join(" ")), troubles: __troubles.filter((t{{ANY}}) => t.says).slice(0, 10) }));
if (__wrong) throw __wrong.e;
