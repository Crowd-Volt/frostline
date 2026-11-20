"""agent-loop lane, round 3 item 1: `frostline type TEXT --into LABEL [--submit [KEY]]`: tap a field, type, press return in one call, by the label
`look` prints (`<secure field>` for a password field), CLI and MCP. The device is a fake (the tree, the focus query, the tap, the key); what is held:
a field that needs a tap, a field that already has focus, a secure field, the submit key and a keyboard with no return key, and that plain
`type TEXT` is untouched. Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_type_into"""
from _scratch import scratch_dir
import argparse
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-ti-'))
sys.dont_write_bytecode = True
_argv = sys.argv
sys.argv = ['frostline']
import frostline as F           # noqa: E402
import frostline_look as LK     # noqa: E402
import frostline_mcp as M       # noqa: E402
sys.argv = _argv


def field(label, value=None, i=1, **kw):
    return dict({'cls': 'RCTUITextField', 'label': label, 'i': i, 'vis': True, 'button': True, 'c': [200.0, 300.0 + i * 40], 'field': True,
                 'value': value, 'text': value, 'f': [10, 290 + i * 40, 300, 30]}, **kw)


def secure(label='Passcode', i=5):
    return {'cls': 'UITextField', 'label': label, 'i': i, 'vis': True, 'button': True, 'c': [200.0, 600.0], 'field': True, 'secure': True, 'f': [10, 590, 300, 30]}


def caption(label, i=0):
    return {'cls': 'RCTParagraphComponentView', 'label': label, 'i': i, 'vis': True, 'c': [60.0, 300.0], 'f': [10, 290, 60, 20]}


def args(text='hello', **kw):
    base = dict(text=text, via=None, verify=False, secret=False, check=True, into=None, index=None, into_wait=0.0, submit=None, replace=False)
    return argparse.Namespace(**dict(base, **kw))


class Box:
    """the pieces cmd_type reaches, replaced"""
    def __init__(self, nodes, focus=None, focus_after_tap=True, keyboard=(), typed_ok=True):
        self.nodes, self.focus, self.focus_after_tap, self.keyboard, self.typed_ok = nodes, focus, focus_after_tap, list(keyboard), typed_ok
        self.log = []
        self.fields_before, self.fields_after = {('a', 1): 'x'}, {('a', 1): 'x'}

    def find_nodes(self, s, ns):
        self.log.append(('find', ns.label))
        return F.match(self.nodes, ns.label, ns.contains) or [], self.nodes

    def text_cmd(self, s, verb, argument='', timeout=10.0, forget=False):
        self.log.append(('query',))
        return dict(self.focus) if self.focus else {'status': 'ok', 'still_first_responder': False}

    def tap_label(self, ns):
        self.log.append(('tap', ns.label, ns.index))
        if self.focus_after_tap:
            self.focus = {'status': 'ok', 'still_first_responder': True, 'after': ''}
        return {'ok': True}

    def type_text(self, a, secret_text=None):
        self.log.append(('type', a.text))
        return {'ok': self.typed_ok, 'text': a.text, 'via': 'hid'}

    def key(self, ns):
        self.log.append(('key', ns.name))
        return {'ok': True, 'key': ns.name}

    def get_tree(self, s, *a, **k):
        return {'nodes': self.nodes + self.keyboard}

    def field_values(self, s, **k):
        return self.fields_before if not any(e[0] == 'key' for e in self.log) else self.fields_after

    def patches(self):
        return [mock.patch.object(F, 'live_session', lambda **k: {'state': 'ready'}), mock.patch.object(F, 'find_nodes', self.find_nodes),
                mock.patch.object(F, 'text_cmd', self.text_cmd), mock.patch.object(F, 'cmd_tap_label', self.tap_label),
                mock.patch.object(F, '_type_text', self.type_text), mock.patch.object(F, 'cmd_key', self.key),
                mock.patch.object(F, 'get_tree', self.get_tree), mock.patch.object(F, 'field_values', self.field_values),
                mock.patch.object(F, 'read_session', lambda: None), mock.patch.object(F.time, 'sleep', lambda s: None)]

    def run(self, a):
        ps = self.patches()
        for p in ps:
            p.start()
        try:
            return F.cmd_type(a)
        finally:
            for p in ps:
                p.stop()

    def verbs(self):
        return [e[0] for e in self.log]


class Into(unittest.TestCase):
    def test_a_field_that_needs_a_tap_is_tapped_then_typed_into(self):
        box = Box([caption('Message'), field('Message', 'x')])
        out = box.run(args('hello', into='Message'))
        self.assertEqual(box.verbs(), ['find', 'query', 'tap', 'query', 'type'])
        self.assertEqual((out['into']['tapped'], out['into']['secure'], out['into']['cls'], out['ok']), (True, False, 'RCTUITextField', True))
        self.assertNotIn('submit', out)

    def test_a_field_that_already_has_focus_is_not_tapped(self):
        box = Box([field('Message', 'draft', i=1), field('Other', 'zzz', i=2)], focus={'status': 'ok', 'still_first_responder': True, 'after': 'draft'})
        out = box.run(args('hello', into='Message'))
        self.assertEqual(box.verbs(), ['find', 'query', 'type'])
        self.assertEqual(out['into']['tapped'], False)

    def test_focus_on_another_field_or_on_one_of_two_alike_is_not_taken_for_the_target(self):
        box = Box([field('Message', 'draft', i=1), field('Other', 'zzz', i=2)], focus={'status': 'ok', 'still_first_responder': True, 'after': 'zzz'})
        self.assertTrue(box.run(args(into='Message'))['into']['tapped'])
        both = Box([field('Name', '', i=1), field('Name', '', i=2)], focus={'status': 'ok', 'still_first_responder': True, 'after': ''})
        self.assertTrue(both.run(args(into='Name'))['into']['tapped'])   # two fields with the same text: cannot tell which, so it taps

    def test_a_tap_that_gives_no_focus_is_an_error_not_a_type_into_nothing(self):
        box = Box([field('Message', 'x')], focus_after_tap=False)
        with mock.patch.object(F, 'TYPE_FOCUS_WAIT_S', 0.01):
            with self.assertRaises(F.Fail) as c:
                box.run(args(into='Message'))
        self.assertEqual(c.exception.kind, 'no-effect')
        self.assertNotIn('type', box.verbs())

    def test_a_missing_label_and_a_label_that_is_not_a_field(self):
        box = Box([caption('Title'), field('Message', 'x')])
        with self.assertRaises(F.Fail) as c:
            box.run(args(into='Nope'))
        self.assertEqual(c.exception.kind, 'not-found')
        self.assertIn('<secure field>', c.exception.extra['next'])
        with self.assertRaises(F.Fail) as c:
            box.run(args(into='Title'))
        self.assertEqual(c.exception.kind, 'usage')
        self.assertIn('not a text field', c.exception.message)
        self.assertEqual(box.verbs().count('type'), 0)

    def test_index_picks_the_nth_match(self):
        box = Box([field('Item', 'a', i=1), field('Item', 'b', i=2)])
        box.run(args(into='Item', index=1))
        self.assertEqual(next(e for e in box.log if e[0] == 'tap')[2], 1)


class Secure(unittest.TestCase):
    def test_look_prints_a_label_that_tap_label_and_type_accept(self):
        nodes = [field('Username', 'me', i=1), secure()]
        shown = LK.screen_nodes(nodes, 50, 402, 874)['labels']
        printed = [r['label'] for r in shown if r['label'].startswith('<')]
        self.assertEqual(printed, ['<secure field>'])
        self.assertEqual(F.SECURE_FIELD_LABEL, printed[0])
        hits = F.match(nodes, printed[0], False)
        self.assertEqual([h['label'] for h in hits], ['Passcode'])   # the field behind it, whatever its own label
        self.assertEqual(F.match(nodes, '<Secure Field>', False), hits)
        self.assertEqual([h['label'] for h in F.match(nodes, 'Passcode', False)], ['Passcode'])   # its own label still works

    def test_type_into_the_secure_field_never_counts_it_as_already_focused(self):
        box = Box([field('Username', 'me', i=1), secure()], focus={'status': 'ok', 'still_first_responder': True, 'after': 'whatever'})
        out = box.run(args('pw', into='<secure field>'))
        self.assertEqual((out['into']['secure'], out['into']['tapped']), (True, True))
        self.assertEqual(out['into']['label'], '<secure field>')

    def test_two_secure_fields_need_an_index(self):
        nodes = [secure('Passcode', 5), dict(secure('Confirm', 6), c=[200.0, 650.0])]
        box = Box(nodes)
        with self.assertRaises(F.Fail) as c:
            box.run(args(into='<secure field>'))
        self.assertIn('2 secure fields', c.exception.message)
        box = Box(nodes)
        box.run(args(into='<secure field>', index=1))
        self.assertEqual(next(e for e in box.log if e[0] == 'tap')[2], 1)

    def test_a_tap_label_call_takes_it_too(self):
        nodes = [secure()]
        self.assertEqual(len(F.match(nodes, '<secure field>', True)), 1)


class Submit(unittest.TestCase):
    def test_submit_presses_return_after_the_text_and_says_so(self):
        box = Box([field('Message', 'x')], keyboard=[{'cls': 'UIKBKeyView', 'label': 'return', 'vis': True, 'c': [350, 800]}])
        out = box.run(args('hello', into='Message', submit='return'))
        self.assertEqual(box.verbs()[-2:], ['type', 'key'])
        self.assertEqual(out['submit'], {'key': 'return', 'ok': True, 'return_key_on_keyboard': True})

    def test_another_key_and_a_field_that_is_already_focused(self):
        box = Box([field('Q', 'x')], focus={'status': 'ok', 'still_first_responder': True, 'after': 'x'})
        out = box.run(args('hello', into='Q', submit='tab'))
        self.assertEqual(box.verbs(), ['find', 'query', 'type', 'get_tree'][:3] + ['key'])
        self.assertEqual((out['into']['tapped'], out['submit']['key']), (False, 'tab'))

    def test_a_keyboard_with_no_return_key_and_no_change_is_said_not_hidden(self):
        box = Box([field('Amount', 'x')], keyboard=[{'cls': 'UIKBKeyView', 'label': '7', 'vis': True, 'c': [100, 700]}])
        out = box.run(args('12', into='Amount', submit='return'))
        self.assertTrue(out['submit']['ok'])
        self.assertFalse(out['submit']['return_key_on_keyboard'])
        self.assertIn('shows no return key and nothing changed', out['submit']['note'])
        box = Box([field('Amount', 'x')])
        box.fields_after = {('a', 1): 'changed'}   # the app answered the key: no note
        self.assertNotIn('note', box.run(args('12', into='Amount', submit='return'))['submit'])

    def test_submit_without_into_types_into_what_has_focus_and_presses_the_key(self):
        box = Box([field('Message', 'x')], focus={'status': 'ok', 'still_first_responder': True})
        out = box.run(args('hello', submit='return'))
        self.assertEqual(box.verbs()[:1], ['type'])
        self.assertIn('submit', out)
        self.assertNotIn('into', out)

    def test_nothing_is_submitted_when_the_typing_failed(self):
        box = Box([field('Message', 'x')], typed_ok=False)
        out = box.run(args('hello', into='Message', submit='return'))
        self.assertFalse(out['ok'])
        self.assertNotIn('key', box.verbs())
        self.assertNotIn('submit', out)


class Replace(unittest.TestCase):
    def test_replace_clears_the_field_before_the_text_and_says_so(self):
        box = Box([field('Name', 'old')])
        out = box.run(args('new', into='Name', replace=True))
        keys = [e[1] for e in box.log if e[0] == 'key']
        self.assertEqual(keys, ['cmd+a', 'backspace'])
        self.assertLess(box.verbs().index('key'), box.verbs().index('type'))
        self.assertTrue(out['replaced'])
        self.assertLess(box.verbs().index('tap'), box.verbs().index('key'))   # focused first, then cleared

    def test_without_replace_the_text_follows_what_was_there(self):
        box = Box([field('Name', 'old')])
        out = box.run(args('new', into='Name'))
        self.assertNotIn('key', box.verbs())
        self.assertNotIn('replaced', out)


class Unchanged(unittest.TestCase):
    def test_plain_type_is_the_old_path_and_a_flow_namespace_without_the_new_fields_works(self):
        box = Box([field('Message', 'x')])
        ps = box.patches()
        for p in ps:
            p.start()
        try:
            out = F.cmd_type(argparse.Namespace(text='hi', via=None, verify=False, secret=False, check=True))
        finally:
            for p in ps:
                p.stop()
        self.assertEqual(box.verbs(), ['type'])
        self.assertEqual(out['text'], 'hi')

    def test_the_parser_and_the_mcp_tool_know_the_options(self):
        a = F.parser().parse_args(['type', '--into', 'Message', '--submit', '--index', '1', '--', 'hello world'])
        self.assertEqual((a.into, a.submit, a.index, a.text), ('Message', 'return', 1, 'hello world'))
        self.assertTrue(F.parser().parse_args(['type', '--replace', 'x']).replace)
        a = F.parser().parse_args(['type', '--submit=go', 'x'])
        self.assertEqual(a.submit, 'go')
        self.assertEqual(M.argv_for('type', {'text': 'hello', 'into': '<secure field>', 'submit': 'return', 'index': 0}),
                         ['type', '--into=<secure field>', '--submit=return', '--index=0', '--', 'hello'])
        self.assertEqual(M.argv_for('type', {'text': 'hi'}), ['type', '--', 'hi'])
        self.assertEqual(M.argv_for('type', {'text': 'hi', 'replace': True}), ['type', '--replace', '--', 'hi'])
        props = {n: s for n, _, s in M.TOOLS}['type']['properties']
        self.assertTrue({'into', 'submit', 'index'} <= set(props))
        self.assertIn('type', M.THEN_LOOK_TOOLS)   # `then: "look"` as for the other verbs


if __name__ == '__main__':
    unittest.main()
