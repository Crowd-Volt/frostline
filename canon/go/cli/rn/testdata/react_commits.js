// A small app that draws three times, as React keeps it, for renders_test.go: node reads an expression from stdin, which ends the counting;
// this file begins it, commits, and prints what the expression gives. Before and after are two fibers that know each other (alternate), a fiber
// that was worked on has the flag 1, and what was left alone is the same child in both.
'use strict'
const expression = require('node:fs').readFileSync(0, 'utf8')
const bundle = 'http://127.112.11.57:8090/index.bundle//&platform=ios&dev=true'
const written = (name, row) => ({ stack: `Error\n    at jsxDEV (${bundle}:1:1)\n    at ${name} (${bundle}:${row}:5)` }) // Metro's lines are react_world.js's
const fiber = (tag, type, props, kids = [], more = {}) => {
  const f = { tag, type, memoizedProps: props, memoizedState: null, child: kids[0] || null, sibling: null, return: null, alternate: null, flags: 1, actualDuration: 0, ...more }
  kids.forEach((kid, i) => { kid.return = f; kid.sibling = kids[i + 1] || null })
  return f
}
const hooks = (...kept) => kept.reduceRight((next, [memoizedState, queue]) => ({ memoizedState, queue, next }), null)
const App = function App() {}, Row = function Row() {}, Careful = function Careful() {}, Themed = function Themed() {}, Still = function Still() {}, Text = function Text() {}, Login = class Login {}
const Theme = { displayName: 'Theme' }, style = (v) => Object.defineProperty({}, 'color', { enumerable: true, configurable: true, get: () => v, set: function throwOnImmutableMutation() {} })
const lazy = () => Object.defineProperty({}, 'work', { enumerable: true, get() { throw new Error('the app was made to work') } })
const still = fiber(0, Still, {})

function draw(turn) {
  const app = fiber(0, App, {}, [], { memoizedState: hooks([{ current: 1 }, null], [turn, {}], ['a', {}]), _debugHookTypes: ['useContext', 'useRef', 'useState', 'useState'], actualDuration: 9 })
  const row = () => {
    const text = fiber(0, Text, {}, [fiber(5, 'RCTText', {}, [], { _debugStack: written('Text', 905) })], { _debugStack: written('Row', 260) })
    const one = fiber(0, Row, { at: 1 }, [text], { _debugStack: written('App', 110), actualDuration: 2 })
    text.child._debugOwner = text
    text._debugOwner = one
    return one
  }
  const careful = fiber(15, Careful, { style: style('#fff'), list: [1, { a: 2 }], onPress() {}, lazy: lazy(), title: turn > 1 ? 'two' : 'one' }, [], { _debugStack: written('App', 120) })
  const themed = fiber(14, { $$typeof: 'memo', type: Themed }, {}, [fiber(0, Themed, {}, [], { dependencies: { firstContext: { context: Theme, memoizedValue: turn > 1, next: null } } })], { _debugStack: written('App', 130) })
  const login = fiber(1, Login, { token: 't' + turn }, [fiber(5, 'RCTInput', { secureTextEntry: process.argv[2] === 'secure' })], { memoizedState: { typed: 'hunt' + turn, n: turn }, _debugStack: written('App', 140) })
  const kids = [row(), row(), careful, themed, login, fiber(0, function Left() {}, {}, [still], { flags: 0 })]
  kids.forEach((kid, i) => { kid.return = app; kid._debugOwner = app; kid.sibling = kids[i + 1] || null })
  app.child = kids[0]
  return fiber(3, null, null, [app], { flags: 0 })
}
function pair(before, after) {
  after.alternate = before
  for (let a = before.child, b = after.child; a && b; a = a.sibling, b = b.sibling) if (a !== b) pair(a, b)
}
const root = { current: draw(0) }, seen = []
const hook = globalThis.__REACT_DEVTOOLS_GLOBAL_HOOK__ = { renderers: new Map([[1, {}]]), getFiberRoots: () => new Set([root]), onCommitFiberRoot(...given) { seen.push([this === hook, ...given]) } }
if (process.argv[2] === 'no-hook') delete hook.onCommitFiberRoot
const theirs = hook.onCommitFiberRoot
const run = (word) => (0, eval)(expression.replace(/\(\{"do":"\w+"\}\)$/, () => `({"do":"${word}"})`))
if (process.argv[2] !== 'nobody') run('start')
if (process.argv[2] === 'app' || process.argv[2] === 'secure') for (const turn of [1, 2, 3]) {
  const next = draw(turn)
  pair(root.current, next)
  root.current = next
  hook.onCommitFiberRoot(1, root, 2, false)
}
const said = (0, eval)(expression)
if (seen.length && (seen.length !== 3 || !seen.every((s) => s[0] && s[1] === 1 && s[2] === root && s[4] === false))) throw new Error("React's own tools were not told as before")
if (hook.onCommitFiberRoot !== theirs || '__frostlineRenders' in globalThis) throw new Error('something of it is left in the app')
process.stdout.write(said)
