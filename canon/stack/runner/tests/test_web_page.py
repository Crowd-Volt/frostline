"""`device web`: what of it runs inside a web page (the scripts in runtime/linux-ui-observer/web_page.m), tried in Node with a stand-in for the page.

What it gives is whole JSON whatever the value is, bounded, and without what stands in a password field; and the console is kept once.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[4] / 'runtime/linux-ui-observer/web_page.m').read_text()
PAGE = r"""
import fs from 'fs';
const {show, keep, ask} = JSON.parse(fs.readFileSync(0));
const heard = {}, Async = (async () => {}).constructor;
globalThis.Node = class {}; globalThis.NodeList = class {}; globalThis.HTMLCollection = class {};
class Element extends Node { constructor(html) { super(); this.nodeType = 1; this.outerHTML = html; } }
globalThis.window = globalThis;
globalThis.addEventListener = (name, f) => { heard[name] = f; };
const field = (type, value, fill) => ({type, value, getAttribute: () => fill});
globalThis.document = {title: 'Shop', body: new Element('<input value="hunter22">'), querySelectorAll: () => [field('password', 'hunter22', null), field('text', '4111111111111111', 'billing cc-number')]};
globalThis.ring = {a: 1}; ring.me = ring;
const real = console.log, out = [];
for (const one of ask) out.push(await new Async(show + 'return show(await (' + one + '\n));')());
const lines = () => new Async(show + keep + 'return show(window.__frostlineConsole.kept.map(x => x.level + " " + x.text));')();
console.log = console.error = () => {};
await lines();
console.log('a', {b: 1}, ring); console.error(new Error('boom'));
heard.error({target: window, message: 'x is not defined', filename: 'a.js', lineno: 3}); heard.unhandledrejection({reason: 'no money'});
for (let i = 0; i < 300; i++) if (i > 4) console.log('hunter22');
const kept = await lines();
real(JSON.stringify({out, kept}));
"""


def script(name):
    found = re.search(r'static NSString \*const ' + name + r' =\n(.*?);\n\n', SOURCE, re.S)
    return ''.join(json.loads('"' + part + '"') for part in re.findall(r'"((?:[^"\\]|\\.)*)"', found.group(1)))


def asked(*ask):
    node = shutil.which('node')
    if not node:
        raise unittest.SkipTest('no Node on this machine')
    said = subprocess.run([node, '--input-type=module', '-e', PAGE], input=json.dumps({'show': script('SHOW'), 'keep': script('KEEP'), 'ask': ask}),
                          capture_output=True, text=True, timeout=60, check=True)
    both = json.loads(said.stdout)
    return [json.loads(one) for one in both['out']], [json.loads(both['kept'])['value']]


class InThePage(unittest.TestCase):
    def test_every_value_is_json(self):
        cases = {'document.title': ('string', 'Shop'), '{a: 1, b: [null, {c: undefined}]}': ('object', {'a': 1, 'b': [None, {}]}), 'undefined': ('undefined', None), 'NaN': ('number', 'NaN'),
                 '10n': ('bigint', '10'), 'ring': ('object', {'a': 1, 'me': '(it holds itself)'}), '({get x() { throw 1; }})': ('object', {'x': '(it throws)'}), 'Promise.resolve(7) // soon': ('number', 7),
                 'new Map([["a", 1]])': ('object', [['a', 1]]), 'new Error("bad")': ('error', 'Error: bad'), 'window': ('object', '(window)')}
        for ask, got in zip(cases, asked(*cases)[0], strict=True):
            self.assertEqual((got['type'], got['value'], got['cut']), (*cases[ask], False), ask)

    def test_what_is_secret_is_left_out(self):
        said = json.dumps(asked('document.body', '"my hunter22 and 4111111111111111"', '({deep: [{p: "hunter22"}]})'))
        self.assertNotIn('4111', said)
        self.assertNotIn('hunter22', said)

    def test_a_large_value_is_cut_and_says_so(self):
        for got in asked('"x".repeat(1e6)', 'Array(1e5).fill(1)', 'Array(500).fill("y".repeat(5000))')[0]:
            self.assertTrue(got['cut'])
            self.assertLess(len(json.dumps(got)), 90_000)

    def test_the_console_is_kept(self):
        kept = asked()[1][0]
        self.assertEqual(kept[0], 'log a {"b":1} [object Object]')
        self.assertTrue(kept[1].startswith('error Error: boom'))
        self.assertEqual(kept[2:5], ['error x is not defined (a.js:3)', 'error a promise was rejected and nobody took it: no money', 'log (hidden)'])
        self.assertLessEqual(len(kept), 300)


if __name__ == '__main__':
    unittest.main()
