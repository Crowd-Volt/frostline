// A small app as React keeps it, for tree_test.go: node reads this, then an expression from stdin, and prints what it is. Two screens lie in
// one stack, so the first is covered; the second has a field with a secret, a button inside memo and forwardRef, and a list.
'use strict'
const bundle = 'http://127.112.11.57:8090/index.bundle//&platform=ios&dev=true'
const react = `${bundle}:1:1`
// the lines of the bundle that Metro names in the test: 100 and more are App.jsx, 200 Login.jsx, 300 Button.jsx, 900 a library
const written = (...lines) => ({ stack: ['Error: react-stack-top-frame', `    at jsxDEV (${react})`, ...lines.map(([name, row]) => `    at ${name} (${bundle}:${row}:5)`)].join('\n') })
function fiber(tag, type, props, kids = [], more = {}) {
  const f = { tag, type, memoizedProps: props, memoizedState: null, child: kids[0] || null, sibling: null, alternate: null, stateNode: null, ...more }
  kids.forEach((kid, i) => { kid.sibling = kids[i + 1] || null })
  return f
}
const view = (name, rect, props, kids) => fiber(5, name, props, kids, { stateNode: { node: rect } })
const words = (text) => fiber(6, null, text)
const part = (type, props, kids, more) => fiber(0, type, props, kids, more)
const Text = function Text() {}, View = function View() {}, Input = function TextInput() {}, List = function FlatList() {}, Navigator = function Navigator() {}
const Login = function Login() {}, Home = function Home() {}, Row = function Row() {}, App = function App() {}
const Button = { $$typeof: 'forward', render: function Button() {} }, Memo = { $$typeof: 'memo', type: Button }

const home = part(Home, {}, [view('RCTView', [0, 0, 400, 800], {}, [part(Text, {}, [view('RCTText', [0, 0, 400, 20], {}, [words('Covered')])], { _debugStack: written(['Home', 150]) })])])
const state = (...kept) => kept.reduceRight((next, memoizedState) => ({ queue: {}, memoizedState, next }), { queue: null, memoizedState: 'an effect', next: null })
const style = Object.defineProperty({}, 'color', { enumerable: true, get: () => '#fff', set: function throwOnImmutableMutation() {} })
const lazy = Object.defineProperty({}, 'work', { enumerable: true, get() { throw new Error('the app was made to work') } })
const label = part(Text, { style, lazy }, [view('RCTText', [30, 710, 340, 20], {}, [words('Sign in')])], { _debugStack: written(['Button', 310]) })
const inner = fiber(11, Button, { title: 'Sign in', apiToken: 'abc', onPress() {} }, [view('RCTView', [20, 700, 360, 40], {}, [label])])
const button = fiber(14, Memo, { title: 'Sign in' }, [inner], { _debugStack: written(['Login', 220]) })
label._debugOwner = inner
const field = part(Input, { testID: 'password', secureTextEntry: true, value: 'hunter2' }, [view('RCTInput', [20, 100, 360, 40], { secureTextEntry: true, text: 'hunter2' })], { _debugStack: written(['Login', 210]) })
const rows = Array.from({ length: 9 }, (_, i) => part(Row, { i }, [view('RCTView', [20, 200 + 40 * i, 360, 40], {}, [part(Text, {}, [view('RCTText', [20, 200 + 40 * i, 300, 20], {}, [words(`Row ${i}`)])], { _debugStack: written(['Row', 260]) })])], { _debugStack: written(['renderItem', 230], ['CellRenderer', 905]) }))
rows.forEach((row) => { row.child.child._debugOwner = row })
const list = part(List, {}, [view('RCTScrollView', [0, 200, 400, 400], {}, rows)], { _debugStack: written(['Login', 225]) })
const login = part(Login, { user: { name: 'Ann\nLee', password: 'x' } }, [view('RCTView', [0, 0, 400, 800], {}, [field, list, button])], { memoizedState: state('hunter2', { open: false }) })
for (const one of [field, list, button]) one._debugOwner = login
const gone = fiber(22, null, null, [part(Text, {}, [view('RCTText', [0, 0, 10, 10], {}, [words('Kept and not shown')])], { _debugStack: written(['Login', 240]) })], { memoizedState: {} })
const screens = view('RNSScreenStack', [0, 0, 400, 800], {}, [part(View, {}, [view('RNSScreen', [0, 0, 400, 800], { stackPresentation: 'push' }, [home])]), view('RNSScreen', [0, 0, 400, 800], { stackPresentation: 'push' }, [login, gone])])
const app = part(App, {}, [part(Navigator, {}, [screens], { _debugStack: written(['App', 110]) })])
app.child._debugOwner = app
const root = fiber(3, null, null, [app])

globalThis.nativeFabricUIManager = { getBoundingClientRect: (node) => node }
globalThis.__REACT_DEVTOOLS_GLOBAL_HOOK__ = { renderers: new Map([[1, {}]]), getFiberRoots: () => new Set([{ current: root }]) }
if (process.argv[2] === 'release') delete globalThis.__REACT_DEVTOOLS_GLOBAL_HOOK__
if (process.argv[2] === 'paper') globalThis.nativeFabricUIManager = undefined
process.stdout.write((0, eval)(require('node:fs').readFileSync(0, 'utf8')))
