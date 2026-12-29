// Put into the running app by flb dev (live/inspector.py), through the inspector socket that React Native opens for its developer tools. It adds no module and changes no file of
// the bundle: it stands around the few functions that Metro and React call for every update, and says what they did.
(function () {
  var G = globalThis, R = G[(G.__METRO_GLOBAL_PREFIX__ || '') + '__ReactRefresh'] || G.__ReactRefresh, D = G.__REACT_DEVTOOLS_GLOBAL_HOOK__;
  if (G.__flbHook) return 'on';
  if (!R || !D || !D.renderers || !D.renderers.size || typeof G.__d !== 'function') return 'early';
  // EVALS counts the pieces of code that Metro's client has run; every word says how far that was, so that flb knows which save it is about
  var hook = G.__flbHook = {took: [], gone: [], empty: new Set(), timer: null, evals: 0, name: null, ran: {}}, say = function (what) { try { G.__flb(JSON.stringify(what)); } catch (e) {} };
  var name = function (t) { return t ? t.displayName || t.name || (t.render && name(t.render)) || (t.type && name(t.type)) || null : null; };
  var family = function (t) { try { return t && (typeof t === 'function' || typeof t === 'object') ? R.getFamilyByType(t) : undefined; } catch (e) { return undefined; } };
  // every component of the project that is on the page: its fiber (React keeps two of each) stands for its state. One that nobody registered with React (a bare React Native 0.88 project registers
  // only what its files export) is a new function after each save of its file and begins again: it is known by its name
  var page = function (root) {
    var found = new Map(), f = root.current, top = f;
    while (f) {
      if (typeof f.type === 'function' || (f.type && typeof f.type === 'object')) {
        var own = family(f.type) || family(f.elementType);
        if (own || typeof f.type === 'function') {
          var state = false, h = f.memoizedState;
          if (typeof f.type === 'function' && f.type.prototype && f.type.prototype.isReactComponent) state = !!(f.stateNode && f.stateNode.state);
          else for (var i = 0; h && typeof h === 'object' && 'next' in h && i < 200; h = h.next, i++) if (h.queue && 'lastRenderedReducer' in h.queue) { state = true; break; }
          if (own || state) found.set(f, {family: own, type: f.type, state: state, name: name(f.type)});
        }
      }
      if (f.child) { f = f.child; continue; }
      while (f && f !== top && !f.sibling) f = f.return;
      if (!f || f === top) break;
      f = f.sibling;
    }
    return found;
  };
  // the project's own components: React registers those of its packages too
  var mine = function (what) {
    var own = new Set(what && what.updatedFamilies ? [...what.updatedFamilies, ...what.staleFamilies] : []), all = G.__r && G.__r.getModules && G.__r.getModules();
    all && all.forEach && all.forEach(function (m) {
      if (!m || !m.isInitialized || !m.verboseName || m.verboseName.indexOf('node_modules/') >= 0) return;
      var e = m.publicModule && m.publicModule.exports, add = function (t) { var f = family(t); f && own.add(f); };
      add(e); if (e && typeof e === 'object') Object.keys(e).forEach(function (k) { var d = Object.getOwnPropertyDescriptor(e, k); if (d && (!d.get || e.__esModule)) try { add(e[k]); } catch (x) {} });
    });
    return own;
  };
  var has = function (map, f) { return map.has(f) || (f.alternate && map.has(f.alternate)); };
  var around = function (object, key, report) {
    var was = object[key];
    if (typeof was !== 'function') return;
    object[key] = function (root, what) {
      var a = null, b = null, had = !!(root && root.current && root.current.child);
      try { a = page(root); } catch (e) {}
      var r = was.apply(this, arguments);
      if (had && !root.current.child) hook.empty.add(root);          // React takes the whole page down when nothing in it caught an error
      try {
        b = page(root); var anew = [], mounted = false, updated = [], again = [], was_there = new Set(); a && a.forEach(function (x) { x.family && was_there.add(x.family); });
        a && a.forEach(function (x, f) { if (x.state && !has(b, f)) hook.gone.push(x); }); hook.gone = hook.gone.slice(-500);
        b.forEach(function (x, f) {
          if (x.family && what && what.updatedFamilies && (what.updatedFamilies.has(x.family) || what.staleFamilies.has(x.family))) mounted = true;
          var i = a && !has(a, f) && x.state ? hook.gone.findIndex(function (g) { return x.family ? g.family === x.family : !g.family && g.name && g.name === x.name && g.type !== x.type; }) : -1;
          if (i >= 0) { hook.gone.splice(i, 1); anew.push(x); }
          if (x.family && what && what.staleFamilies && what.staleFamilies.has(x.family) && was_there.has(x.family) && !has(a, f)) again.push(x.name || 'a component');
        });
        if (anew.length) { var own = mine(what); anew = anew.filter(function (x) { return !x.family || own.has(x.family); }).map(function (x) { return x.name || 'a component'; }); }
        if (what && what.updatedFamilies) [what.updatedFamilies, what.staleFamilies].forEach(function (s) { s.forEach(function (f) { updated.push(name(f.current)); }); });
        report({mounted: mounted, anew: anew, updated: updated, again: again});
      } catch (e) { report({mounted: null, anew: [], updated: []}); }
      return r;
    };
  };
  var drawn = [];
  D.renderers.forEach(function (r) { around(r, 'scheduleRefresh', function (x) { drawn.push(x); }); around(r, 'scheduleRoot', function (x) { x.mounted = true; drawn.push(x); }); });
  var told = function (key) {
    hook.took.push([key, hook.evals, hook.name]);
    if (!hook.timer) hook.timer = setTimeout(function () { hook.timer = null; var all = hook.took; hook.took = []; say({k: 'took', all: all}); }, 0);
  };
  // Metro's client asks for this function at every update and runs the code itself when there is none, as in a bare project: with it every update is known by its text
  var define = G.__d, theirs = G.globalEvalWithSourceUrl, run = typeof theirs === 'function' ? theirs : function (code) { return (0, eval)(code); };
  G.__d = function (factory, id, needs, called) { if (typeof called === 'string') hook.name = called; return define.apply(this, arguments); };
  G.globalEvalWithSourceUrl = function (code) {
    hook.evals++; hook.name = null; var h = 2166136261, n = String(code).length;
    for (var i = 0; i < n; i++) h = Math.imul(h ^ code.charCodeAt(i), 16777619);
    var key = n + ':' + (h >>> 0).toString(16); hook.ran[key] = (hook.ran[key] || 0) + 1;
    try { return run.apply(this, arguments); } finally { told(key); }
  };
  // ALL: [number, key, code, url] as Metro sent them, one after the other. The newest text of each module runs now, unless this JavaScript has run it already
  hook.bring = function (all) {
    var last = {}, counts = {}; all.forEach(function (x) { last[x[0]] = x[1]; });
    all.forEach(function (x) { if (last[x[0]] === x[1] && !hook.ran[x[1]]) G.globalEvalWithSourceUrl(x[2], x[3]); });
    all.forEach(function (x) { counts[x[1]] = hook.ran[x[1]] || 0; }); return JSON.stringify(counts);
  };
  var refresh = R.performReactRefresh;
  R.performReactRefresh = function () {
    drawn = []; var evals = hook.evals;
    say({k: 'refreshed', evals: evals});          // before it, not after: a page can take seconds to draw, and until then nobody could tell this from a file that no page uses yet
    try { return refresh.apply(this, arguments); }
    finally {
      var all = drawn;
      requestAnimationFrame(function () { requestAnimationFrame(function () { hook.empty.forEach(function (x) { if (x.current.child) hook.empty.delete(x); }); say({k: 'drawn', evals: evals, roots: all, empty: hook.empty.size > 0}); }); });
    }
  };
  var full = R.performFullRefresh;
  R.performFullRefresh = function (reason) { say({k: 'full', reason: String(reason || '')}); return full.apply(this, arguments); };
  var error = console.error;
  console.error = function (e) {
    try { if (e && typeof e === 'object' && typeof e.stack === 'string') say({k: e.preventSymbolication ? 'uncompiled' : 'thrown', evals: hook.evals, name: String(e.name || 'Error'), message: String(e.message || e), stack: e.stack, components: typeof e.componentStack === 'string' ? e.componentStack : ''}); } catch (x) {}
    return error.apply(this, arguments);
  };
  return 'on';
})()
