  // What tree.js and renders.js both say of a component: its name, where it was written, and a value in few words. It stands inside each of them.
  var TEXT = 200, FRAMES = 12;
  var frames = [], frameAt = Object.create(null);
  var secrets = new Set();
  function called(type) {
    if (typeof type === 'function') return type.displayName || type.name || '';
    if (type && typeof type === 'object') return type.displayName || called(type.render || type.type);
    return '';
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
