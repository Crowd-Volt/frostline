"""review/preview: states keyed by their normalised tree, the diff of two sets, and the page. No device."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'preview'))
import diff as D     # noqa: E402
import states as S   # noqa: E402

PNG = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00'
       b'\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82')
CLOCK = {'role': 'text', 'label': '4:29\u202fPM', 'c': [73.5, 32.2]}
WIFI = {'role': 'text', 'label': '3 of 3 Wi-Fi bars', 'c': [308.5, 31.3], 'value': 'SSID, 3 of 3 Wi-Fi bars'}


def row(label, y, role='text', x=201.0):
    return {'role': role, 'label': label, 'c': [x, y]}


LOGIN = [CLOCK, WIFI, row('Log In', 120), row('Email', 300, 'field'), row('Tap to log in!', 600, 'button')]
WELCOME = [CLOCK, WIFI, row('Your app, almost ready for launch!', 377), row("Let's go!", 779, 'button')]
FEED = [CLOCK, row('Feed', 120), row('Updated 5 min ago', 200), row('Posted Dec 3, 2026 at 10:41 AM', 260)]


def bundle(root: Path, states: dict, declared=None, broke=None, rev='r') -> Path:
    (root / 'cp').mkdir(parents=True)
    cps = []
    for i, (cid, rows) in enumerate(states.items()):
        (root / 'cp' / (cid + '.tree.json')).write_text(json.dumps({'w': 402, 'h': 874, 'rows': rows}))
        (root / 'cp' / (cid + '.jpg')).write_bytes(PNG)
        cps.append({'id': cid, 'label': cid.capitalize(), 'step': str(i + 1), 'tree': 'cp/%s.tree.json' % cid,
                    'view': 'cp/%s.jpg' % cid})
    flow = {'result': 'broken' if broke else 'passed', 'declared': [{'id': d} for d in (declared or list(states))],
            'steps_total': 9, 'steps_run': 9}
    if broke:
        flow['broke_at'] = broke
    actions = [{'verb': 'tap', 'target': {'label': 'Go'}, 'into': c['id']} for c in cps]
    (root / 'bundle.json').write_text(json.dumps({'format': 'frostline.review/1', 'checkpoints': cps, 'actions': actions,
                                                  'flow': flow, 'app': {'name': 'App'}, 'source': {'revision': rev}}))
    return root


class Normalise(unittest.TestCase):
    def test_the_status_bar_and_self_changing_text_never_change_the_key(self):
        a = S.norm_rows(LOGIN)
        later = [dict(CLOCK, label='11:02 AM'), dict(WIFI, label='1 of 3 Wi-Fi bars')] + LOGIN[2:]
        self.assertEqual(S.tree_hash(a), S.tree_hash(S.norm_rows(later)))
        self.assertNotIn('Wi-Fi', json.dumps(a))
        feed2 = FEED[:2] + [row('Updated 12 min ago', 200), row('Posted Jan 14, 2027 at 9:05 PM', 260)]
        self.assertEqual(S.tree_hash(S.norm_rows(FEED)), S.tree_hash(S.norm_rows(feed2)))
        self.assertEqual(S.norm_text('id 3f2a9c1e-0b7d-4c55-9a43-5d0e8f1b2c3d at 2026-12-21T19:20:33Z'), 'id <id> at <timestamp>')

    def test_text_and_layout_changes_change_the_key(self):
        base = S.tree_hash(S.norm_rows(WELCOME))
        self.assertNotEqual(base, S.tree_hash(S.norm_rows(WELCOME[:2] + [row('Your app is ready!', 377)] + WELCOME[3:])))
        moved = WELCOME[:2] + [row('Your app, almost ready for launch!', 330)] + WELCOME[3:]
        self.assertNotEqual(base, S.tree_hash(S.norm_rows(moved)))
        jitter = WELCOME[:2] + [row('Your app, almost ready for launch!', 377.9)] + WELCOME[3:]
        self.assertEqual(base, S.tree_hash(S.norm_rows(jitter)))   # under the grid: the same state

    def test_the_system_keyboard_is_one_row_whatever_its_keys(self):
        keys = [dict(row('return', 779, 'button'), keyboard=True), dict(row('Dictate', 840, 'button'), keyboard=True)]
        a, b = S.norm_rows(LOGIN + keys), S.norm_rows(LOGIN + keys[:1])
        self.assertEqual(S.tree_hash(a), S.tree_hash(b))
        self.assertEqual(a[-1], {'role': 'keyboard', 'label': 'shown'})
        self.assertNotEqual(S.tree_hash(a), S.tree_hash(S.norm_rows(LOGIN)))   # a keyboard that came up is a change

    def test_text_that_changes_by_itself_moves_its_own_centre_and_keeps_the_key(self):
        ig = [__import__('re').compile(r'#\d+')]
        a = S.norm_rows([row('route=tabs#9', 88, x=346.2)], ig)
        b = S.norm_rows([row('route=tabs#10', 88, x=342.1)], ig)   # right-aligned: one more digit, 4 points to the left
        self.assertEqual(S.tree_hash(a), S.tree_hash(b))
        self.assertNotEqual(S.tree_hash(a), S.tree_hash(S.norm_rows([row('route=tabs#9', 120, x=346.2)], ig)))   # another line
        self.assertEqual(S.tree_hash(S.norm_rows([row('Updated 9:41 AM', 300, x=180.4)])),
                         S.tree_hash(S.norm_rows([row('Updated 12:05 PM', 300, x=186.9)])))

    def test_a_feeds_short_times_never_change_the_key(self):
        # a post's age as feeds write it: its own label ("· 22s"), or a piece of a longer one between dots
        a = S.norm_rows([row('· 22s', 170, x=190.2), row('now', 200), row('Bob · 59m · Edited', 230)])
        b = S.norm_rows([row('· 1m', 170, x=187.9), row('3s', 200), row('Bob · 1h · Edited', 230)])
        self.assertEqual(S.tree_hash(a), S.tree_hash(b))
        for text in ('5m tape', 'Buy now', 'Now', '1080', '24 h delivery', 'v2s', '· 22 likes', '10K', '7d', '· 4 m of rope'):
            with self.subTest(text=text):
                self.assertEqual(S.norm_text(text), text)   # content: a change in it is a change

    def test_caller_patterns_are_ignored(self):
        a = S.norm_rows([row('Order #48213', 200)], [__import__('re').compile(r'#\d+')])
        self.assertEqual(a[0]['label'], 'Order <ignored>')


class Diff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_diff(self, base: Path, head: Path, *extra) -> dict:
        out = self.root / 'out'
        self.assertEqual(D.main(['--base', str(base), '--head', str(head), '--out', str(out), *extra]), 0)
        return json.loads((out / 'diff.json').read_text())

    def test_classes(self):
        changed = WELCOME[:2] + [row('Your app is ready for launch!', 330)] + WELCOME[3:]
        base = bundle(self.root / 'b', {'login': LOGIN, 'welcome': WELCOME, 'old': FEED})
        head = bundle(self.root / 'h', {'login': [dict(CLOCK, label='9:41 AM')] + LOGIN[1:], 'welcome': changed,
                                        'sheet': [row('A new sheet', 400)]})
        d = self.run_diff(base, head)
        got = {s['label']: s['class'] for s in d['states']}
        self.assertEqual(got, {'Login': 'unchanged', 'Welcome': 'changed', 'Sheet': 'added', 'Old': 'removed'})
        self.assertEqual(d['verdict'], 'changed')
        self.assertEqual(d['sentence'], 'Adds 1 screen, changes 1, removes 1. 1 unchanged.')
        w = next(s for s in d['states'] if s['label'] == 'Welcome')
        self.assertEqual(w['text'], {'added': ['Your app is ready for launch!'], 'removed': ['Your app, almost ready for launch!']})
        self.assertIn('+text "Your app is ready for launch!" @200,328', w['tree_diff'])
        self.assertEqual([s['label'] for s in d['states']], ['Login', 'Welcome', 'Sheet', 'Old'])   # head order, removed last
        page = (self.root / 'out/index.html').read_text()
        self.assertIn('before (base)', page)
        self.assertEqual(len(list((self.root / 'out/assets').iterdir())), 5)   # 2 changed, 1 added, 1 removed, 1 unchanged

    def test_a_row_that_differs_only_in_a_token_is_named_and_not_counted(self):
        home = LOGIN + [row('30s', 700, 'button', x=80.0)]
        head = LOGIN + [row('60s', 700, 'button', x=82.0)]
        d = self.run_diff(bundle(self.root / 'b', {'login': home}), bundle(self.root / 'h', {'login': head}))
        self.assertEqual((d['verdict'], d['sentence']), ('clean', 'No change in 1 state.'))
        self.assertEqual(d['states'][0]['class'], 'unchanged')
        self.assertEqual(d['states'][0]['not_counted'], {'rows': 1, 'kinds': ['an age'], 'texts': [{'before': '30s', 'after': '60s', 'rows': 1}]})
        self.assertIn('Login: 1 row differs only in an age and is not counted: “30s” → “60s”.', (self.root / 'out/index.html').read_text())
        self.assertIn('In 1 state, rows differ only in what changes by itself', (self.root / 'out/summary.md').read_text())

    def test_the_line_of_a_changed_screen_has_only_the_rows_the_tree_diff_has_not(self):
        def feed(age, clock, title, y):   # the title is the real change; the last row's age differs, and it moved
            return [CLOCK, row(title, 120), *(row('· %s' % age, at) for at in (200, 300, 400)), row('Sent at %s' % clock, 500),
                    row('Read at 9:41 AM', 560), row('· %s' % age, y)]
        base = bundle(self.root / 'b', {'feed': feed('46s', '4:47 PM', 'Feed', 600)})
        d = self.run_diff(base, bundle(self.root / 'h', {'feed': feed('36s', '4:50 PM', 'News', 640)}))
        s = d['states'][0]
        self.assertEqual((s['class'], s['text']), ('changed', {'added': ['News'], 'removed': ['Feed']}))
        self.assertEqual(s['not_counted'], {'rows': 4, 'kinds': ['an age', 'a time'], 'texts': [
            {'before': '· 46s', 'after': '· 36s', 'rows': 3}, {'before': 'Sent at 4:47 PM', 'after': 'Sent at 4:50 PM', 'rows': 1}]})
        self.assertIn('4 rows differ only in an age or a time and are not counted: “· 46s” → “· 36s” (3 rows), “Sent at 4:47 PM” → '
                      '“Sent at 4:50 PM”.', (self.root / 'out/index.html').read_text())

    def test_the_line_stays_short_and_says_where_long_texts_part(self):
        def rows(m):
            return [row('%s, posted <b>%d%d min ago' % ('A long label ' * 5, i, m), 100 + 40 * i) for i in range(1, 6)]
        d = self.run_diff(bundle(self.root / 'b', {'feed': rows(1)}), bundle(self.root / 'h', {'feed': rows(2)}))
        self.assertEqual((d['verdict'], len(d['states'][0]['not_counted']['texts'])), ('clean', 5))
        page = (self.root / 'out/index.html').read_text()
        self.assertIn('“… posted &lt;b&gt;11 min ago” → “… posted &lt;b&gt;12 min ago”', page)
        self.assertIn(' and 2 more.', page)

    def test_the_status_bar_the_keyboard_and_equal_texts_are_not_named(self):
        key = dict(row('9:41', 700), keyboard=True)
        base = bundle(self.root / 'b', {'feed': FEED + [key]})
        head = bundle(self.root / 'h', {'feed': [dict(CLOCK, label='9:41 AM')] + FEED[1:] + [dict(key, label='9:42')]})
        d = self.run_diff(base, head)
        self.assertEqual(d['verdict'], 'clean')
        self.assertNotIn('not_counted', d['states'][0])
        self.assertNotIn('Not counted', (self.root / 'out/index.html').read_text())

    def test_a_broken_head_flow_does_not_remove_the_states_it_never_reached(self):
        base = bundle(self.root / 'b', {'login': LOGIN, 'welcome': WELCOME})
        head = bundle(self.root / 'h', {'login': LOGIN}, declared=['login', 'welcome'],
                      broke={'step': 7, 'cmd': 'tapOn', 'target': 'Tap to log in!', 'error': 'no visible element'})
        d = self.run_diff(base, head, '--note', 'The head flow broke on its first run and was run once more.')
        self.assertEqual({s['label']: s['class'] for s in d['states']}, {'Login': 'unchanged', 'Welcome': 'not-reached'})
        self.assertEqual(d['notes'], ['The head flow broke on its first run and was run once more.'])
        self.assertIn('run once more', (self.root / 'out/index.html').read_text())
        self.assertIn('_The head flow broke on its first run and was run once more\\._', (self.root / 'out/summary.md').read_text())
        self.assertEqual(d['verdict'], 'broken')
        self.assertEqual(d['broken'][0]['step'], 7)
        self.assertTrue(d['sentence'].startswith('The flow broke at step 7: no visible element.'))

    def test_a_renamed_state_with_the_same_tree_is_unchanged(self):
        d = self.run_diff(bundle(self.root / 'b', {'home': WELCOME}), bundle(self.root / 'h', {'welcome': WELCOME}))
        self.assertEqual([s['class'] for s in d['states']], ['unchanged'])
        self.assertEqual(d['sentence'], 'No change in 1 state.')

    def test_untrusted_labels_are_text_on_the_page_and_in_the_markdown(self):
        evil = '@someone <img src=x onerror=alert(1)> [link](https://example.com)'
        base = bundle(self.root / 'b', {'login': LOGIN})
        head = bundle(self.root / 'h', {'login': LOGIN[:2] + [row(evil, 120)] + LOGIN[3:]})
        self.run_diff(base, head)
        page = (self.root / 'out/index.html').read_text()
        self.assertNotIn('<img src=x', page)
        self.assertIn('&lt;img src=x onerror=alert(1)&gt;', page)
        self.assertIn("default-src 'none'", page)   # the page loads nothing but its own pictures
        md = (self.root / 'out/summary.md').read_text()
        self.assertNotIn('[link](', md)
        self.assertIn('\\<img', md)   # a backslash-escaped < is shown, never parsed as a tag
        self.assertIn('@&#8203;someone', md)

    def test_a_crawled_map_is_a_state_set_too(self):
        # the seam: a map folder of nodes keyed by tree hash and edges of recorded inputs, against a flow bundle
        m = self.root / 'map'
        (m / 'nodes').mkdir(parents=True)
        nodes = []
        for name, rows in (('a', LOGIN), ('b', WELCOME[:2] + [row('Welcome back!', 377)] + WELCOME[3:])):
            key = S.tree_hash(S.norm_rows(rows))
            (m / 'nodes' / (key + '.tree.json')).write_text(json.dumps({'w': 402, 'h': 874, 'rows': rows}))
            (m / 'nodes' / (key + '.jpg')).write_bytes(PNG)
            nodes.append({'key': key, 'tree': 'nodes/%s.tree.json' % key, 'view': 'nodes/%s.jpg' % key})
        edges = [{'from': nodes[0]['key'], 'to': nodes[1]['key'], 'input': {'verb': 'tap', 'target': {'label': 'Tap to log in!'}}, 'ok': True}]
        (m / 'map.json').write_text(json.dumps({'format': 'frostline.map/1', 'nodes': nodes, 'edges': edges, 'revision': 'h'}))
        mapped = S.load(m)
        self.assertEqual(mapped.source, 'map')
        self.assertEqual([s.key for s in mapped.states], [n['key'] for n in nodes])
        self.assertEqual(mapped.states[1].into, ['tap Tap to log in!'])
        d = self.run_diff(bundle(self.root / 'b', {'login': LOGIN, 'welcome': WELCOME}), m)
        self.assertEqual(sorted(s['class'] for s in d['states']), ['changed', 'unchanged'])

    def test_bad_input_exits_2(self):
        self.assertEqual(D.main(['--base', str(self.root), '--head', str(self.root), '--out', str(self.root / 'o')]), 2)
        b = bundle(self.root / 'b', {'login': LOGIN})
        self.assertEqual(D.main(['--base', str(b), '--head', str(b), '--out', str(self.root / 'o'), '--ignore', '(']), 2)

    def test_a_bundle_never_points_outside_itself(self):
        b = bundle(self.root / 'b', {'login': LOGIN})
        j = json.loads((b / 'bundle.json').read_text())
        j['checkpoints'][0]['view'] = '../../etc/passwd'
        j['checkpoints'][0]['tree'] = '/etc/hostname'
        (b / 'bundle.json').write_text(json.dumps(j))
        s = S.load(b).states[0]
        self.assertIsNone(s.image)
        self.assertEqual(s.rows, [])


if __name__ == '__main__':
    unittest.main()
