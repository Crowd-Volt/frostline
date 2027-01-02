// What React knows of the screen, read and not changed: an expression that `frostline rn tree` has the app's own debugger work out
// (Runtime.evaluate). Written in the words of ES5, because it does not pass through the project's compiler.
// ASK is {} for the tree: {screen: [w, h], stacks: [stack line, ...], nodes: [[parent, name, [x, y, w, h], text, id, label, owner, [frame, ...]], ...]},
// or {props: [number of a node, ...]} for what those have: {picked: [{name, props, state}, ...]}. {error} when there is nothing to read.
(function (ASK) {
  'use strict';
  var FIBERS = 60000, NODES = 6000, TEXT = 200, FRAMES = 12;
  var hook = globalThis.__REACT_DEVTOOLS_GLOBAL_HOOK__;
  if (!hook || !hook.renderers || typeof hook.getFiberRoots !== 'function') return JSON.stringify({error: 'no-react'});
  var fabric = globalThis.nativeFabricUIManager;
  var covered = new Set(), screen = [0, 0];
  var frames = [], frameAt = Object.create(null), nodes = [], fibers = [], seen = new Map(), walked = 0, cut = false, hosts = 0, placed = 0;

  function called(type) {
    if (typeof type === 'function') return type.displayName || type.name || '';
    if (type && typeof type === 'object') return type.displayName || called(type.render || type.type);
    return '';
  }
  function place(fiber) {
    hosts++;
    try {
      var at = fiber.stateNode, r = null;
      if (at && at.node && fabric && fabric.getBoundingClientRect) r = fabric.getBoundingClientRect(at.node, true);
      if (!r) {
        var open = at && at.canonical && at.canonical.publicInstance || at;
        var box = open && open.getBoundingClientRect && open.getBoundingClientRect();
        r = box && [box.x, box.y, box.width, box.height];
      }
      if (!r || !isFinite(r[0] + r[1] + r[2] + r[3])) return null;
      placed++;
      return [r[0], r[1], r[2], r[3]];
    } catch (e) { return null; }
  }
  function join(a, b) {
    if (!a || !b) return a || b;
    if (!(b[2] > 0 && b[3] > 0)) return a;
    if (!(a[2] > 0 && a[3] > 0)) return b;
    var x = Math.min(a[0], b[0]), y = Math.min(a[1], b[1]);
    return [x, y, Math.max(a[0] + a[2], b[0] + b[2]) - x, Math.max(a[1] + a[3], b[1] + b[3]) - y];
  }
  // where the element was written: React 19 keeps a stack, React 18 the file itself
  function written(fiber) {
    var source = fiber._debugSource, stack = fiber._debugStack, out = [];
    if (source && source.fileName) return [keep('= (' + source.fileName + ':' + (source.lineNumber || 0) + ':' + (source.columnNumber || 0) + ')')];
    try { stack = stack && (typeof stack === 'string' ? stack : stack.stack); } catch (e) { stack = ''; }
    if (!stack) return out;
    var lines = String(stack).split('\n');
    for (var i = 1; i < lines.length && out.length < FRAMES; i++) out.push(keep(lines[i]));
    return out;
  }
  function keep(line) {
    line = line.slice(0, 2000);
    if (frameAt[line] === undefined) { frameAt[line] = frames.length; frames.push(line); }
    return frameAt[line];
  }
  function string(x) { return typeof x === 'string' ? x.slice(0, TEXT) : ''; }

  // one value in few words; whoever holds a secret is not read
  function told(x, deep) {
    try {
      switch (typeof x) {
        case 'string': return secrets.has(x) ? '<secret>' : JSON.stringify(x.length > TEXT ? x.slice(0, TEXT) + '…' : x);
        case 'function': return 'ƒ ' + (x.name || '');
        case 'object':
          if (x === null) return 'null';
          if (x.$$typeof) return '<' + (typeof x.type === 'string' ? x.type : called(x.type) || '…') + '>';
          if (Array.isArray(x)) return deep > 1 ? '[' + x.length + ']' : '[' + x.slice(0, 5).map(function (v) { return told(v, deep + 1); }).join(', ') + (x.length > 5 ? ', … ' + x.length : '') + ']';
          var names = Object.keys(x);
          if (deep > 1) return '{' + names.length + '}';
          return '{' + names.slice(0, 8).map(function (k) { return k + ': ' + named(k, x, deep + 1); }).join(', ') + (names.length > 8 ? ', …' : '') + '}';
        default: return String(x).slice(0, TEXT);
      }
    } catch (e) { return '?'; }
  }
  function named(key, from, deep) {
    if (/pass(word|wd|code|phrase)|secret|token|credential|authorization|api_?key|\botp\b|\bpin\b/i.test(key) && typeof from[key] !== 'boolean' && typeof from[key] !== 'function') return '<secret>';
    var d = Object.getOwnPropertyDescriptor(from, key);
    // a getter would be work of the app, but for those that React Native itself puts on a style to tell of who changes it
    return d && d.get && !/throwOnImmutableMutation/.test(d.set && d.set.name) ? 'a getter' : told(from[key], deep);
  }
  var secrets = new Set();
  function props(fiber) {
    var p = fiber.memoizedProps, out = {};
    if (!p || typeof p !== 'object') return out;
    Object.keys(p).slice(0, 40).forEach(function (k) { if (k !== 'children') out[k] = named(k, p, 0); });
    return out;
  }
  function state(fiber) {
    var s = fiber.memoizedState, out = [];
    if (fiber.tag === 1) return s ? [told(s, 0)] : [];
    for (var n = 0; s && typeof s === 'object' && 'next' in s && n < 60; s = s.next, n++) if (s.queue) out.push(told(s.memoizedState, 0)); // what useState and useReducer keep
    return out;
  }

  // A stack of screens keeps the ones below mounted, in their full size: what a later one covers is not on the screen.
  function cover(stack) {
    var list = [], todo = [stack.child];
    while (todo.length) {
      var f = todo.pop();
      if (!f) continue;
      todo.push(f.sibling);
      if (f.tag === 5 && f.type === 'RNSScreen') list.push(f);
      else todo.push(f.child);
    }
    for (var i = list.length - 1, over = false; i >= 0; i--) {
      if (over) covered.add(list[i]);
      var p = list[i].memoizedProps || {};
      if (!p.stackPresentation || p.stackPresentation === 'push') over = true;
    }
  }
  function away(fiber) {
    var p = fiber.memoizedProps || {};
    return covered.has(fiber) || fiber.type === 'RNSScreen' && p.activityState === 0 || /^RNS(Bottom)?Tabs?Screen$/.test(fiber.type) && p.isFocused === false;
  }

  // the whole tree without recursion: a list of ten thousand rows is as deep as it is long in some apps
  function walk(root) {
    var stack = [{fiber: root, parent: -1, own: null}];
    while (stack.length) {
      var top = stack[stack.length - 1], fiber = top.fiber;
      if (!top.begun) {
        top.begun = true;
        if (++walked > FIBERS) { cut = true; return; }
        top.node = -1;
        top.rect = null;
        top.text = '';
        var p = fiber.memoizedProps;
        var hidden = fiber.tag === 22 && fiber.memoizedState !== null || fiber.tag === 5 && away(fiber); // kept, and not shown
        if (fiber.tag === 5 && !hidden) {
          if (fiber.type === 'RNSScreenStack') cover(fiber);
          top.rect = place(fiber);
          if (top.rect && top.rect[2] * top.rect[3] > screen[0] * screen[1] && stack.length < 40) screen = [top.rect[2], top.rect[3]];
          if (p && p.secureTextEntry) [p.value, p.text, p.defaultValue].forEach(function (v) { if (typeof v === 'string' && v) secrets.add(v); });
        } else if (fiber.tag === 6) top.text = string(fiber.memoizedProps);
        else if (fiber.type && fiber.tag !== 9 && fiber.tag !== 10) {
          var name = called(fiber.type);
          if (name) {
            if (nodes.length === NODES) { cut = true; return; }
            top.node = nodes.length;
            seen.set(fiber, top.node);
            fibers.push(fiber);
            nodes.push([top.parent, name.slice(0, TEXT), null, '', string(p && (p.testID || p.nativeID)), string(p && (p.accessibilityLabel || p['aria-label'] || p.placeholder)), fiber._debugOwner || null, ASK.props ? [] : written(fiber)]);
          }
        }
        if (fiber.child && !hidden) { stack.push({fiber: fiber.child, parent: top.node >= 0 ? top.node : top.parent}); continue; }
      }
      stack.pop();
      if (top.node >= 0) {
        nodes[top.node][2] = top.rect && top.rect.map(function (v) { return Math.round(v * 10) / 10; });
        nodes[top.node][3] = top.text.slice(0, TEXT);
      }
      var above = stack[stack.length - 1], next = fiber.sibling;
      if (fiber === root) next = null;
      // above is the parent, or nothing at the root: brothers take each other's place
      if (above) {
        if (above.fiber.tag !== 5 || !above.rect) above.rect = join(above.rect, top.rect);
        if (top.text && above.text.length < TEXT) above.text += (above.text && fiber.tag !== 6 ? ' ' : '') + top.text;
        if (next) stack.push({fiber: next, parent: top.parent});
      }
    }
  }
  hook.renderers.forEach(function (_, id) {
    hook.getFiberRoots(id).forEach(function (root) {
      if (!cut && root.current) walk(root.current);
    });
  });
  nodes.forEach(function (n) { var o = n[6] && (seen.has(n[6]) ? n[6] : n[6].alternate); n[6] = o && seen.has(o) ? seen.get(o) : -1; });
  if (ASK.props) return JSON.stringify({picked: ASK.props.map(function (i) { return fibers[i] ? {name: nodes[i][1], props: props(fibers[i]), state: state(fibers[i])} : {}; })});
  return JSON.stringify({screen: screen, stacks: frames, nodes: nodes, cut: cut, hosts: hosts, placed: placed});
})
