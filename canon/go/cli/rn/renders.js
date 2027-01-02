// Which components render again, and why: an expression that `frostline rn renders` has the app's own debugger work out (Runtime.evaluate), in
// the words of ES5. ASK is {do: "start"}, "look" or "stop". From start on it is told of each commit by the hook that a development build
// keeps for React's own tools, compares the tree before with the tree after, and counts. It calls nothing of the app and changes nothing of it.
// The answer: {commits, stacks, cut, secure, ms, parts: [[name, renders, mounts, unneeded, follow, ms, memo, [frame, ...], [frame, ...], parent,
// [[hook, times, from, to], ...], [[prop, new, same, function, element], ...], [[context, times], ...]], ...]}, or {error}.
(function (ASK) {
  'use strict';
  //words.js
  var FIBERS = 60000, PARTS = 1500, EACH = 40, SAME = 300;
  var hook = globalThis.__REACT_DEVTOOLS_GLOBAL_HOOK__;
  if (!hook || !hook.renderers || typeof hook.getFiberRoots !== 'function') return JSON.stringify({error: 'no-react'});
  var book = globalThis.__frostlineRenders;

  // what two values hold is the same, as far as SAME steps of looking tell; no getter of the app is called
  function alike(a, b, left, deep) {
    if (Object.is(a, b)) return true;
    if (!a || !b || typeof a !== 'object' || typeof b !== 'object' || deep > 4 || --left.steps < 0) return false;
    var proto = Object.getPrototypeOf(a);
    if (proto !== Object.getPrototypeOf(b) || proto !== Object.prototype && proto !== null && !Array.isArray(a) || a.$$typeof) return false;
    var names = Object.keys(a);
    if (names.length !== Object.keys(b).length || names.length > 200) return false;
    for (var i = 0; i < names.length; i++) {
      var x = Object.getOwnPropertyDescriptor(a, names[i]), y = Object.getOwnPropertyDescriptor(b, names[i]);
      if (!y || !('value' in x) !== !('value' in y)) return false;
      if ('value' in x ? !alike(x.value, y.value, left, deep + 1) : !/throwOnImmutableMutation/.test(x.set && x.set.name) || !alike(a[names[i]], b[names[i]], left, deep + 1)) return false;
    }
    return true;
  }
  function entry(list, key, fresh) {
    for (var i = 0; i < list.length; i++) if (list[i][0] === key) return list[i];
    if (list.length === EACH) return fresh;
    list.push(fresh);
    return fresh;
  }
  // the names of a component's hooks as React notes them, one for each place in its list of states
  function hooks(fiber) {
    var names = [], count = Object.create(null), places = {useContext: 0, useDebugValue: 0, use: 0, useTransition: 2, useSyncExternalStore: 2, useActionState: 3, useFormState: 3};
    (fiber._debugHookTypes || []).forEach(function (type) {
      count[type] = (count[type] || 0) + 1;
      for (var n = places[type] === undefined ? 1 : places[type]; n > 0; n--) names.push(type + ' ' + count[type]);
    });
    return names;
  }

  function begin() {
    var was = hook.onCommitFiberRoot, at = new Map(), parts = [], now = globalThis.performance && performance.now ? function () { return performance.now(); } : Date.now;
    if (typeof was !== 'function') return null;
    var me = {on: true, commits: 0, parts: parts, cut: false, secure: false, ms: 0};
    function part(fiber) {
      var one = at.get(fiber.type);
      if (one) return one;
      var name = called(fiber.type);
      if (!name || parts.length === PARTS) { me.cut = me.cut || !!name; return null; }
      var over = fiber.return, lent = over && over.tag === 14 ? over : fiber; // memo has the element that was written
      one = {name: name, renders: 0, mounts: 0, unneeded: 0, follow: 0, ms: 0, memo: fiber.tag === 15 || over && over.tag === 14, parent: 0,
        written: {_debugSource: lent._debugSource, _debugStack: lent._debugStack}, inner: null, states: [], props: [], contexts: []};
      at.set(fiber.type, one);
      parts.push(one);
      return one;
    }
    // something that the component wrote itself tells in which file it is made
    function inner(one, fiber) {
      for (var f = fiber.child, n = 0; f && !one.inner && n < 6; f = f.child, n++)
        if (f._debugOwner && (f._debugOwner === fiber || f._debugOwner === fiber.alternate) && (f._debugStack || f._debugSource)) one.inner = {_debugSource: f._debugSource, _debugStack: f._debugStack};
    }
    function own(fiber, before, one) {
      var moved = false, a = before.memoizedState, b = fiber.memoizedState, n;
      if (fiber.tag === 1) {
        if (a !== b) {
          moved = true;
          Object.keys(b || {}).concat(Object.keys(a || {}).filter(function (k) { return !b || !(k in b); })).forEach(function (k) {
            if (!a || !b || !Object.is(a[k], b[k])) state('state.' + k, a ? named(k, a, 0) : '', b ? named(k, b, 0) : '');
          });
        }
      } else {
        var names = null;
        for (n = 0; a && b && typeof a === 'object' && typeof b === 'object' && 'next' in a && 'next' in b && n < 200; a = a.next, b = b.next, n++)
          if (b.queue && !Object.is(a.memoizedState, b.memoizedState)) {
            moved = true;
            names = names || hooks(fiber);
            state(names[n] || 'hook ' + (n + 1), told(a.memoizedState, 0), told(b.memoizedState, 0));
          }
      }
      function state(name, from, to) {
        var s = entry(one.states, name, [name, 0, '', '']);
        s[1]++; s[2] = from; s[3] = to;
      }
      var c = fiber.dependencies && fiber.dependencies.firstContext, d = before.dependencies && before.dependencies.firstContext;
      for (n = 0; c && d && n < 100; c = c.next, d = d.next, n++) if (c.context === d.context && !Object.is(c.memoizedValue, d.memoizedValue)) {
        moved = true;
        entry(one.contexts, c.context.displayName || 'a context', [c.context.displayName || 'a context', 0])[1]++;
      }
      return moved;
    }
    function rendered(fiber, before, above) {
      var one = part(fiber);
      if (!one) return above;
      inner(one, fiber);
      one.ms += spent(fiber, before);
      if (!before) { one.mounts++; return above; }
      one.renders++;
      var moved = own(fiber, before, one), a = before.memoizedProps || {}, b = fiber.memoizedProps || {}, real = false, any = false;
      if (a !== b) Object.keys(b).concat(Object.keys(a).filter(function (k) { return !(k in b); })).forEach(function (k) {
        var x = Object.getOwnPropertyDescriptor(a, k), y = Object.getOwnPropertyDescriptor(b, k);
        if (x && y && ('value' in x ? Object.is(x.value, y.value) : x.get === y.get)) return;
        any = true;
        x = x && x.value; y = y && y.value;
        var p = entry(one.props, k, [k, 0, 0, 0, 0]);
        if (typeof x === 'function' && typeof y === 'function') p[3]++;
        else if (k === 'children' || y && y.$$typeof) { p[4]++; real = true; }
        else if (alike(x, y, {steps: SAME}, 0)) p[2]++;
        else { p[1]++; real = true; }
      });
      if (!moved && !any) one.parent++;
      if (!moved && !real) one.unneeded++;
      // the outermost one that changed is the cause: a list below it sets a state of its own from what it is given
      if (above) above.follow++;
      return above || (moved ? one : null);
    }
    function spent(fiber, before) {
      var ms = fiber.actualDuration || 0;
      if (!before || before.child !== fiber.child) for (var c = fiber.child; c; c = c.sibling) ms -= c.actualDuration || 0;
      return ms > 0 ? ms : 0;
    }
    function commit(root) {
      var todo = [[root.current, root.current.alternate, null]], walked = 0;
      while (todo.length) {
        var top = todo.pop(), fiber = top[0], before = top[1], above = top[2], tag = fiber.tag;
        if (++walked > FIBERS) { me.cut = true; return; }
        if (tag === 5 && fiber.memoizedProps && fiber.memoizedProps.secureTextEntry) me.secure = true;
        if (tag === 0 || tag === 1 || tag === 11 || tag === 15) if (!before || ((fiber.flags === undefined ? fiber.effectTag : fiber.flags) & 1)) above = rendered(fiber, before, above);
        if (before && before.child === fiber.child) continue; // nothing below was worked on
        for (var c = fiber.child; c; c = c.sibling) todo.push([c, before ? c.alternate : null, above]);
      }
    }
    // a field that hides what is typed may be there already
    hook.renderers.forEach(function (_, id) {
      hook.getFiberRoots(id).forEach(function (root) {
        for (var todo = [root.current], n = 0; todo.length && n < FIBERS; n++) {
          var f = todo.pop();
          if (f.tag === 5 && f.memoizedProps && f.memoizedProps.secureTextEntry) me.secure = true;
          if (f.sibling) todo.push(f.sibling);
          if (f.child) todo.push(f.child);
        }
      });
    });
    function told1(id, root) {
      var out = was.apply(this, arguments);
      if (me.on) {
        var t = now();
        try { me.commits++; commit(root); } catch (e) { me.cut = true; }
        me.ms += now() - t;
      }
      return out;
    }
    hook.onCommitFiberRoot = told1;
    me.end = function () {
      me.on = false;
      if (hook.onCommitFiberRoot === told1) hook.onCommitFiberRoot = was;
    };
    return me;
  }

  if (ASK.do === 'start') {
    if (book) book.end();
    delete globalThis.__frostlineRenders;
    book = begin();
    if (book) globalThis.__frostlineRenders = book;
    return JSON.stringify(book ? {started: true} : {error: 'no-hook'});
  }
  if (!book) return JSON.stringify({error: 'not-running'});
  if (ASK.do === 'stop') { book.end(); delete globalThis.__frostlineRenders; }
  // where somebody types a password no text is told: a state has held each letter of it
  function value(text) { return book.secure && /"/.test(text) ? '<text>' : text; }
  return JSON.stringify({commits: book.commits, cut: book.cut, secure: book.secure, ms: book.ms, parts: book.parts.map(function (p) {
    return [p.name.slice(0, TEXT), p.renders, p.mounts, p.unneeded, p.follow, Math.round(p.ms * 10) / 10, !!p.memo, written(p.written), p.inner ? written(p.inner) : [], p.parent,
      p.states.map(function (s) { return [s[0], s[1], value(s[2]), value(s[3])]; }), p.props, p.contexts];
  }), stacks: frames});
})
