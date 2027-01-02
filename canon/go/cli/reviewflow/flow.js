// What a Maestro flow's commands become. A name is matched as in Maestro: the whole of it, without case, or as a pattern.
const __fold = (s) => s.replace(/[‘’‚‛′ʼ]/g, "'").replace(/[“”„‟″]/g, '"').toLowerCase().trim();
const __is = (want, has) => {
  if (!has) return false;
  if (__fold(has) === __fold(want)) return true;
  try { return new RegExp("^(?:" + want + ")$", "is").test(has); } catch { return false; }
};
// Where one stands to another, by their middles: a page's rows have no edges here.
const __sides = { above: (a, b) => a[1] < b[1], below: (a, b) => a[1] > b[1], leftOf: (a, b) => a[0] < b[0], rightOf: (a, b) => a[0] > b[0] };
const __hits = (s) => {
  let hits = fl.snapshot().all(200).filter((n) => !n.keyboard && (s.text === undefined || __is(s.text, n.label) || __is(s.text, n.value)) && (s.id === undefined || __is(s.id, n.id)) &&
    (s.enabled === undefined || s.enabled === !n.disabled));
  for (const [side, holds] of Object.entries(__sides)) if (s[side]) {
    const from = __hits(s[side]);
    hits = hits.filter((n) => from.some((m) => holds(n.c, m.c)));
  }
  // counted from the top of the screen down and in one row from the left, as Maestro does; below 0 from the end
  if (s.index !== undefined) {
    const hit = hits.sort((p, q) => Math.trunc(p.c[1]) - Math.trunc(q.c[1]) || p.c[0] - q.c[0]).at(s.index);
    return hit ? [hit] : [];
  }
  const rank = (n) => (n.disabled ? 4 : 0) + (s.text !== undefined && __fold(n.label) !== __fold(s.text) ? 2 : 0) + (n.role === "text" ? 1 : 0);
  return [...hits].sort((p, q) => rank(p) - rank(q));
};
const __there = (s) => __hits(s).length > 0;
const __said = (s) => s.text ?? s.id ?? s.point ?? "";
const __wait = (s, want, ms) => {
  try { __phone.wait(() => __there(s) === want, { timeout: Math.max(0.5, ms / 1000), every: 0.25 }); } catch (e) {
    if (e.code !== "timeout") throw e;
    const seen = fl.snapshot().visible_text(16);
    throw new Error((want ? "“" + __said(s) + "” is not on the screen" : "“" + __said(s) + "” is still on the screen") + ". On the screen: " + [...seen].join(" | "));
  }
};
// What the flow waits for after an input belongs to that input: it is still recorded while the page comes.
const __later = { see: [], act: null };
__flush = () => {
  const { act, see } = __later;
  __later.act = null; __later.see = [];
  if (!act) { for (const s of see) s(); return; }
  if (see.length) __inside = () => { for (const s of see) s(); };
  try { act(); } finally { __inside = null; }
};
const __input = (name, act) => { __flush(); __later.act = () => { __name = name; try { act(); } finally { __name = ""; } }; };
const __see = (s, want, ms) => { __later.see.push(() => __wait(s, want, ms)); };
let __copied = "";
const __copy = (s) => { __later.see.push(() => { __wait(s, true, 10000); const n = __hits(s)[0]; __copied = n?.label || n?.value || ""; }); };
const __xy = (p) => {
  const [w, h] = {{SIZE}}, at = p.split(",").map((v) => v.trim());
  return [0, 1].map((k) => at[k].endsWith("%") ? parseFloat(at[k]) / 100 * (k ? h : w) : parseFloat(at[k]));
};
const __press = (s, o) => __input(__said(s), () => {
  let at;
  if (s.point === undefined) {
    __wait(s, true, 10000);
    const hit = __hits(s)[0];
    at = hit?.c;
    __name = hit?.label || __name; // the name of what was found says more than the pattern that found it
  } else at = __xy(s.point);
  if (Object.keys(o).length) __d.tap({ x: at[0], y: at[1] }, o); else __d.tap(at[0], at[1]);
});
const __swipe = (way, ms) => __input(way.toLowerCase(), () => {
  const [w, h] = {{SIZE}}, q = { UP: [0.5, 0.5, 0.5, 0.1], DOWN: [0.5, 0.2, 0.5, 0.9], LEFT: [0.9, 0.5, 0.1, 0.5], RIGHT: [0.1, 0.5, 0.9, 0.5] }[way];
  __d.swipe(q[0] * w, q[1] * h, q[2] * w, q[3] * h, ms);
});
const __drag = (from, to, ms) => __input("", () => { const a = __xy(from), b = __xy(to); __d.swipe(a[0], a[1], b[0], b[1], ms); });
const __scrollTo = (s, way, ms) => __input(__said(s), () => __take(() => {
  __did.push({ verb: "scroll to", target: __said(s) }); __effect.push(-1);
  const [w, h] = {{SIZE}}, until = Date.now() + ms, up = way === "UP", across = way === "LEFT" || way === "RIGHT", back = way === "LEFT";
  while (!__there(s)) {
    if (Date.now() > until) throw new Error("“" + __said(s) + "” did not come by scrolling.");
    if (across) __phone.swipe(w * (back ? 0.2 : 0.8), h / 2, w * (back ? 0.8 : 0.2), h / 2, 700); else __phone.swipe(w / 2, h * (up ? 0.3 : 0.7), w / 2, h * (up ? 0.7 : 0.3), 700);
    __still();
  }
}));
// A link that starts an app which was stopped: the app starts again, and then it is given the link.
const __cold = (url) => __input(url, () => __take(() => {
  __did.push({ verb: "open", target: url }); __effect.push(-1);
  __phone.relaunch(); __still(); __phone.device.openUrl(url);
}));
const __rest = (ms) => { __later.see.push(() => { try { __phone.wait({ still: true, ms: 300, timeout: Math.max(1, ms / 1000) }); } catch (e) { if (e.code !== "timeout") throw e; } }); };
const __try = (act) => { try { __flush(); act(); __flush(); } catch (e) { __later.act = null; __later.see = []; if (e.code === "run-stopped" || e === __enough) throw e; } };
// Maestro's retry: the commands from the start again, up to so many times, when one of them fails.
const __retry = (more, act) => {
  __flush();
  for (;; more--) {
    try { act(); __flush(); return; } catch (e) {
      __later.act = null; __later.see = [];
      if (more < 1 || e.code === "run-stopped" || e === __enough) throw e;
    }
  }
};
