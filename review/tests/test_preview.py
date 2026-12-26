"""review/preview: states keyed by their normalised tree, the diff of two sets, and the page. No device."""
from __future__ import annotations

import json
import re
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'preview'))
import cover as C    # noqa: E402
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


def bundle(root: Path, states: dict, declared=None, broke=None, rev='r', size=(402, 874), device=None) -> Path:
    (root / 'cp').mkdir(parents=True)
    cps = []
    for i, (cid, rows) in enumerate(states.items()):
        (root / 'cp' / (cid + '.tree.json')).write_text(json.dumps({'w': size[0], 'h': size[1], 'rows': rows}))
        (root / 'cp' / (cid + '.jpg')).write_bytes(PNG)
        cps.append({'id': cid, 'label': cid.capitalize(), 'step': str(i + 1), 'tree': 'cp/%s.tree.json' % cid,
                    'view': 'cp/%s.jpg' % cid})
    flow = {'result': 'broken' if broke else 'passed', 'declared': [{'id': d} for d in (declared or list(states))],
            'steps_total': 9, 'steps_run': 9}
    if broke:
        flow['broke_at'] = broke
    actions = [{'verb': 'tap', 'target': {'label': 'Go'}, 'into': c['id']} for c in cps]
    (root / 'bundle.json').write_text(json.dumps({'format': 'frostline.review/1', 'checkpoints': cps, 'actions': actions,
                                                  'flow': flow, 'app': {'name': 'App'}, 'source': {'revision': rev}, 'viewport': {'device': device}}))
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

    def test_the_markdown_follows_the_actions_one_rule(self):
        import subprocess
        rule = Path(__file__).resolve().parents[2] / 'canon/ci/action/md.sh'
        for typed in ('Order #1', 'GH-1 gh-x', 'from $5 to $6', '$$x$$', '\\$x$ \\#2', '@a <b> [x](y) | `c`', 'a\tb'):
            with self.subTest(typed):
                said = subprocess.run(['bash', '-c', '. "$1"; md_text "$2"', 'md', str(rule), typed], text=True, capture_output=True, check=True).stdout
                self.assertEqual(D.md(typed), said)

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

    def test_the_status_bar_is_as_high_as_the_screens_own(self):
        for size, bar in (((402, 874), 59), ((669, 951), 59), ((874, 402), 0), ((951, 669), 0), ((820, 1180), 29), ((1180, 820), 29),
                          ((744, 1133), 29), ((1133, 744), 29), ((1032, 1376), 29), ((None, 874), 59), ((0, 874), 59), (('402', 874), 59)):
            with self.subTest(size):
                self.assertEqual(S.status_bar({'w': size[0], 'h': size[1]}), bar)
        self.assertEqual(S.status_bar(None), 59)

    def test_a_change_in_an_ipads_navigation_bar_is_a_change(self):
        """An iPad's navigation bar begins at 24 pt. Read with a phone's 59 pt its title and buttons were taken for the status bar."""
        clock = [{'role': 'text', 'label': '12:36 PM', 'c': [42.5, 11.8]}, {'role': 'text', 'label': '3 of 3 Wi-Fi bars', 'c': [760.0, 11.8]}]
        later = [{**clock[0], 'label': '12:51 PM'}, {**clock[1], 'label': '2 of 3 Wi-Fi bars'}]
        for i, size in enumerate(((820, 1180), (1180, 820))):
            with self.subTest(size):
                was = bundle(self.root / f'a{i}', {'home': [*clock, row('Home', 42), row('Text', 300)]}, size=size)
                now = bundle(self.root / f'b{i}', {'home': [*later, row('House', 42), row('Text', 300)]}, size=size)
                d = self.run_diff(was, now)
                self.assertEqual([s['class'] for s in d['states']], ['changed'])
                self.assertEqual(d['states'][0]['text'], {'added': ['House'], 'removed': ['Home']})
                self.assertEqual(d['normalise']['status_bar_pt'], 29)
                same = bundle(self.root / f'c{i}', {'home': [*later, row('Home', 42), row('Text', 300)]}, size=size)
                self.assertEqual([s['class'] for s in self.run_diff(was, same)['states']], ['unchanged'])   # its own clock is no change
                old = bundle(self.root / f'd{i}', {'home': [*clock, row('5 min ago', 42), row('Text', 300)]}, size=size)
                new = bundle(self.root / f'e{i}', {'home': [*later, row('9 min ago', 42), row('Text', 300)]}, size=size)
                self.assertEqual([t['after'] for t in self.run_diff(old, new)['states'][0]['not_counted']['texts']], ['9 min ago'])

    def test_the_first_row_of_a_phone_on_its_side_is_the_apps(self):
        was = bundle(self.root / 'a', {'home': [row('Home', 22), row('Text', 300)]}, size=(874, 402))
        now = bundle(self.root / 'b', {'home': [row('House', 22), row('Text', 300)]}, size=(874, 402))
        self.assertEqual([s['class'] for s in self.run_diff(was, now)['states']], ['changed'])
        up = bundle(self.root / 'c', {'home': [row('Home', 22), row('Text', 300)]})
        self.assertEqual(self.run_diff(up, now)['normalise']['status_bar_pt'], [0, 59])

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


class Devices(unittest.TestCase):
    """one app on an iPhone and an iPad: each state once, with both beside each other"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.n = 0

    def pair(self, device: str, base: dict, head: dict, **more: object) -> list[str]:
        self.n += 1
        size = (820, 1180) if 'iPad' in device else (402, 874)
        b = bundle(self.root / f'b{self.n}', base, size=size, device=device)
        h = bundle(self.root / f'h{self.n}', head, size=size, device=device, **more)
        return ['--base', str(b), '--head', str(h)]

    def run_diff(self, *args: str) -> tuple[dict, str, str]:
        out = self.root / 'out'
        self.assertEqual(D.main([*args, '--out', str(out)]), 0)
        return json.loads((out / 'diff.json').read_text()), (out / 'summary.md').read_text(), (out / 'index.html').read_text()

    def test_a_change_on_the_ipad_alone_is_told_as_one(self) -> None:
        welcome = [*WELCOME[:2], row('Your iPad app is ready!', 377), *WELCOME[3:]]
        d, md, page = self.run_diff(*self.pair('iPhone 17', {'login': LOGIN, 'welcome': WELCOME}, {'login': LOGIN, 'welcome': WELCOME}),
                                    *self.pair('iPad (A16)', {'login': LOGIN, 'welcome': WELCOME}, {'login': LOGIN, 'welcome': welcome}))
        self.assertEqual((d['verdict'], d['sentence']), ('changed', 'iPhone 17: No change in 2 states. iPad (A16): Changes 1 screen. 1 unchanged.'))
        self.assertEqual([(x['name'], x['verdict'], x['summary']['changed']) for x in d['devices']], [('iPhone 17', 'clean', 0), ('iPad (A16)', 'changed', 1)])
        self.assertEqual([(s['device'], s['label'], s['class']) for s in d['states']],
                         [('iPhone 17', 'Login', 'unchanged'), ('iPhone 17', 'Welcome', 'unchanged'), ('iPad (A16)', 'Login', 'unchanged'), ('iPad (A16)', 'Welcome', 'changed')])
        self.assertEqual((d['summary']['changed'], d['summary']['unchanged']), (1, 3))
        self.assertIn('| Welcome | nothing | “Your app\\, almost ready for launch\\!” is now “Your iPad app is ready\\!” |', md)
        self.assertIn('<li><b>Welcome</b> on iPad (A16): “Your app, almost ready for launch!” is now “Your iPad app is ready!”</li>', page)
        self.assertIn('- **iPhone 17:** ✅ No change in 2 states\\.', md)
        # Welcome: one picture of the iPhone, two of the iPad, each as wide as its screen is; Login: with the unchanged ones, both devices
        self.assertIn('grid-template-columns:minmax(0,402fr) minmax(0,820fr) minmax(0,820fr);max-width:%dpx' % round(2042 * D.SCALE_MOST + 32), page)
        self.assertIn('<figure class="one" style="grid-column:1;max-width:%dpx">' % round(402 * D.SCALE_MOST), page)   # below its own device's name
        self.assertIn('<h3 style="grid-column:2/span 2">iPad (A16)', page)
        self.assertEqual(page.count('<h2>Welcome</h2>'), 1)
        self.assertIn('<h2>Unchanged on every device</h2>', page)
        self.assertIn('<h3>Login</h3><div class="pair"><figure style="width:%dpx">' % round(402 * D.SMALL), page)
        self.assertIn('<figure style="width:%dpx">' % round(820 * D.SMALL), page)

    def test_what_is_the_same_on_both_is_said_once(self) -> None:
        one, two = [LOGIN[0], row('Version 58', 700)], [LOGIN[0], row('Version 59', 700)]
        wide = [LOGIN[0], row('Version 60', 700)]
        _, _, page = self.run_diff(*self.pair('iPhone 17', {'about': one}, {'about': two}), *self.pair('iPad', {'about': one}, {'about': two}),
                                   *self.pair('iPhone Air', {'about': one}, {'about': wide}))
        self.assertEqual(page.count('Version 59”</p>'), 1)
        self.assertIn('<p class="into">iPhone 17 and iPad: “Version 58” is now “Version 59”</p>', page)
        self.assertIn('<p class="into">iPhone Air: “Version 58” is now “Version 60”</p>', page)
        self.assertIn('<li><b>About</b> on iPhone 17 and iPad: “Version 58” is now “Version 59”</li><li><b>About</b> on iPhone Air: “Version', page)
        self.assertEqual(page.count('what changed in the screen’s text'), 3)   # each device has a tree of its own

    def test_each_picture_on_the_page_is_a_file_beside_it(self) -> None:
        _, _, page = self.run_diff(*self.pair('iPhone 17', {'a': LOGIN, 'b': WELCOME}, {'a': LOGIN, 'b': FEED}), *self.pair('iPad', {'a': LOGIN}, {'a': LOGIN, 'b': FEED}))
        named = re.findall('src="([^"]+)"', page)
        self.assertEqual(len(named), len(set(named)))
        self.assertEqual({Path(n).name for n in named}, {p.name for p in (self.root / 'out/assets').iterdir()})
        self.assertEqual(len(named), 5)   # a: one of each device; b: two of the iPhone, one of the iPad, which had none before
        self.assertIn('no picture', page)

    def test_a_state_one_device_does_not_have_says_so(self) -> None:
        d, md, page = self.run_diff(*self.pair('iPhone 17', {'a': LOGIN, 'menu': FEED}, {'a': LOGIN, 'menu': FEED}), *self.pair('iPad', {'a': LOGIN}, {'a': LOGIN}))
        self.assertEqual(d['verdict'], 'clean')
        self.assertIn('| Menu | nothing | — |', md)
        self.assertIn('no such state', page)

    def test_a_flow_that_breaks_on_one_device_breaks_the_preview(self) -> None:
        broke = {'step': '7', 'cmd': 'tapOn', 'target': 'Go <b>', 'error': 'no visible element'}
        d, md, page = self.run_diff(*self.pair('iPhone 17', {'a': LOGIN}, {'a': LOGIN}), *self.pair('iPad', {'a': LOGIN, 'b': FEED}, {'a': LOGIN}, declared=['a', 'b'], broke=broke))
        self.assertEqual(d['verdict'], 'broken')
        self.assertEqual([(b['device'], b['side'], b['step']) for b in d['broken']], [('iPad', 'head', '7')])
        self.assertIn('iPad: **Broke** at step 7', md)
        self.assertIn('iPad: the flow broke at step 7', page)
        self.assertNotIn('<b>Go', page)
        self.assertNotIn('Go <b>', page)
        # a break on one device is the whole's result, also beside a change on another, whichever comes first
        broken = self.pair('iPad', {'a': LOGIN, 'b': FEED}, {'a': LOGIN}, declared=['a', 'b'], broke=broke)
        changed = self.pair('iPhone 17', {'a': LOGIN}, {'a': FEED})
        self.assertEqual([self.run_diff(*x, *y)[0]['verdict'] for x, y in ((broken, changed), (changed, broken))], ['broken', 'broken'])

    def test_devices_of_one_name_are_told_apart_and_one_result_for_all_is_said_once(self) -> None:
        d, _, page = self.run_diff(*self.pair('iPhone 17', {'a': LOGIN}, {'a': LOGIN}), *self.pair('iPhone 17', {'a': LOGIN}, {'a': LOGIN}), *self.pair('<i>x</i>', {'a': LOGIN}, {'a': LOGIN}))
        self.assertEqual([x['name'] for x in d['devices']], ['iPhone 17', 'iPhone 17 (2)', '<i>x</i>'])
        self.assertEqual(d['sentence'], 'iPhone 17, iPhone 17 (2) and <i>x</i>: No change in 1 state.')
        self.assertNotIn('<i>x', page)
        d, _, _ = self.run_diff(*(x for _ in range(3) for x in self.pair('iPad', {'a': LOGIN}, {'a': LOGIN})))
        self.assertEqual([x['name'] for x in d['devices']], ['iPad', 'iPad (2)', 'iPad (3)'])

    def test_what_changes_by_itself_is_named_with_its_device(self) -> None:
        later = [CLOCK, FEED[1], row('Updated 9 min ago', 200), FEED[3]]
        d, md, page = self.run_diff(*self.pair('iPhone 17', {'feed': FEED}, {'feed': FEED}), *self.pair('iPad', {'feed': FEED}, {'feed': later}))
        self.assertEqual(d['verdict'], 'clean')
        self.assertIn('Feed, iPad: 1 row differs only in an age', page)
        self.assertIn('are not counted; the page names them', md)

    def test_devices_that_do_not_fit_beside_each_other_go_on_in_a_new_row(self) -> None:
        two = [self.pair(name, {'a': LOGIN}, {'a': FEED}) for name in ('iPhone 17', 'iPhone Air', 'iPad')]
        _, _, page = self.run_diff(*two[0], *two[2])
        self.assertEqual(page.count('<div class="devices"'), 1)          # an iPhone and an iPad, before and after: one row
        _, _, page = self.run_diff(*(x for p in two for x in p))
        rows = re.findall('<div class="devices" style="grid-template-columns:([^;]*);.*?(?=<div class="devices"|<p class="into")', page)
        self.assertEqual([r.count('minmax') for r in rows], [4, 2])      # both iPhones, then the iPad
        self.assertEqual(re.findall('<h3 style="grid-column:([^"]*)">([^<]*)', page), [('1/span 2', 'iPhone 17'), ('3/span 2', 'iPhone Air'), ('1/span 2', 'iPad')])
        self.assertEqual(page.count('<img '), 6)

    def test_the_two_commits_are_links_to_the_repository(self) -> None:
        one, two = '1a2b3c4d5e6f7a8b9c0d1a2b3c4d5e6f7a8b9c0d', 'f' * 40
        repo = 'https://github.com/o/app'
        b, h = bundle(self.root / 'cb', {'a': LOGIN}, rev=one), bundle(self.root / 'ch', {'a': LOGIN}, rev=two)
        for args in (['--base', str(b), '--head', str(h)], ['--base', str(b), '--head', str(h)] * 2):   # one device, and two
            _, md, page = self.run_diff(*args, '--repo-url', repo)
            self.assertIn(f'Base [`{one[:12]}`]({repo}/commit/{one}), head [`{two[:12]}`]({repo}/commit/{two}).', md)
            self.assertIn(f'Base <a class="key" href="{repo}/commit/{one}">{one[:12]}</a> · head <a class="key" href="{repo}/commit/{two}">', page)
            for more in ([], ['--repo-url', 'javascript:x'], ['--repo-url', 'https://x/"><b>']):   # no address, or not one: no link
                _, md, page = self.run_diff(*args, *more)
                self.assertIn(f'Base `{one[:12]}`, head `{"f" * 12}`.', md)
                self.assertNotIn('<a ', page)
        odd = bundle(self.root / 'co', {'a': LOGIN}, rev='../../x"onclick')   # a bundle's own words are never put in an address
        _, md, page = self.run_diff('--base', str(odd), '--head', str(h), '--repo-url', repo)
        self.assertEqual((md.count('/commit/'), page.count('/commit/')), (1, 1))

    def test_small_pictures_go_on_below_when_the_page_is_narrow(self) -> None:
        _, _, page = self.run_diff(*self.pair('iPhone 17', {'a': LOGIN}, {'a': LOGIN}), *self.pair('iPad', {'a': LOGIN}, {'a': LOGIN}))
        self.assertRegex(page, r'\.unch \.pair\{[^}]*flex-wrap:wrap')   # else two iPhones and an iPad are 522 points wide on a phone

    def test_every_device_needs_both_sides(self) -> None:
        both = self.pair('iPhone 17', {'a': LOGIN}, {'a': LOGIN})
        self.assertEqual(D.main([*both, *both[:2], '--out', str(self.root / 'o')]), 2)

    def test_one_device_has_no_list_of_devices(self) -> None:
        d, _, _ = self.run_diff(*self.pair('iPhone 17', {'a': LOGIN}, {'a': LOGIN}))
        self.assertNotIn('devices', d)
        self.assertNotIn('device', d['states'][0])
        self.assertEqual(d['head']['device'], 'iPhone 17')


W, H = 402, 874
HOME = [CLOCK] + [row('Post number %d' % i, 100 + 60 * i, x=120.0) for i in range(12)]
SHEET = [row('Cancel', 90, 'button', x=300.0), row('What is new?', 200, 'field', x=300.0)]


def draw(rows: list) -> list[bytearray]:
    """a white screen with each label written at its row's centre: 8 pt letters, each a fixed pattern of strokes"""
    out = [bytearray(b'\xff' * W) for _ in range(H)]
    for r in rows:
        x0, y0 = int(r['c'][0]) - 4 * len(r['label']), int(r['c'][1]) - 6
        for i, letter in enumerate(r['label']):
            bits = zlib.crc32(letter.encode()) if letter != ' ' else 0
            for k in range(24):
                if bits >> k & 1:
                    for dy in range(3):
                        out[y0 + k // 6 * 3 + dy][x0 + 8 * i + k % 6] = 20
    return out


def mix(under: list, top: list, seen: float) -> list[bytearray]:
    """`under` seen through `top` by this share"""
    return [bytearray(round(seen * a + (1 - seen) * b) for a, b in zip(p, q)) for p, q in zip(under, top)]


def png(lines: list) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    raw = b''.join(b'\0' + bytes(v for v in line for _ in range(3)) for line in lines)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw, 1)) + chunk(b'IEND', b''))


class HeadOfThePage(unittest.TestCase):
    """what changed, a line for each screen, at most TOP_MOST of them, and no line for one that did not"""

    def test_it_names_the_changed_screens_and_how_many_more_there_are(self) -> None:
        old = {'s%d' % i: [CLOCK, row('Old %d' % i, 300)] for i in range(D.TOP_MOST + 1)}
        new = {'s%d' % i: [CLOCK, row('New %d' % i, 300)] for i in range(D.TOP_MOST + 1)}
        with tempfile.TemporaryDirectory() as tmp:
            sides = [str(bundle(Path(tmp) / side, {'login': LOGIN, **states})) for side, states in (('b', old), ('h', new))]
            self.assertEqual(D.main(['--base', sides[0], '--head', sides[1], '--out', tmp + '/out']), 0)   # one device
            page = (Path(tmp) / 'out/index.html').read_text()
        lines = re.findall('<li>(.*?)</li>', re.findall('<ul class="what">(.*?)</ul>', page)[0])
        self.assertEqual(lines, ['<b>S%d</b>: “Old %d” is now “New %d”' % (i, i, i) for i in range(D.TOP_MOST)] + ['and 1 more, below'])


class InWords(unittest.TestCase):
    """what became of a screen, as the head of the page says it"""

    def said(self, before: list, after: list) -> tuple[list[str], ...]:
        return D.reworded(S.norm_rows(before), S.norm_rows(after))

    def line(self, before: list, after: list) -> str:
        sides = [S.StateSet('bundle', Path(), [S.State(key, 'a', 'A', 0, S.norm_rows(rows))], None, None) for key, rows in (('k1', before), ('k2', after))]
        return D.in_words(D.diff(*sides)['entries'][0])

    def test_a_text_that_took_anothers_place(self) -> None:
        page = [row('App Info', 656), row('Client Version', 708, x=84), row('58.0.9', 708, x=352), row('Supported SDK', 760, x=92), row('58.0.0', 760, x=352)]
        newer = [*page[:2], row('59.0.2', 708, x=352), page[3], row('59.0.0', 760, x=352)]
        self.assertEqual(self.said(page, newer), (['“58.0.9” is now “59.0.2”', '“58.0.0” is now “59.0.0”'], [], []))
        # two of one line: each follows the nearer one, whichever way round the tree has them
        self.assertEqual(self.said([row('A', 300, x=40), row('B', 300, x=300)], [row('D', 300, x=304), row('C', 300, x=44)]), (['“A” is now “C”', '“B” is now “D”'], [], []))

    def test_what_came_and_what_went(self) -> None:
        self.assertEqual(self.said([row('Home', 100), row('Help', 200, 'button')], [row('Home', 100), row('Copy', 400, 'button')]), ([], ['“Help”'], ['“Copy”']))
        # not a successor: a button does not become a line of text
        self.assertEqual(self.said([row('Help', 200, 'button')], [row('Copied', 200)]), ([], ['“Help”'], ['“Copied”']))

    def test_a_switch_says_its_value(self) -> None:
        on, off = {**row('Wi-Fi', 300, 'switch'), 'value': '1'}, {**row('Wi-Fi', 300, 'switch'), 'value': '0'}
        self.assertEqual(self.said([on], [off]), (['“Wi-Fi”: “1” is now “0”'], [], []))
        self.assertEqual(self.said([row('Name', 300, 'field')], [{**row('Name', 300, 'field'), 'value': 'Ada'}]), (['“Name”: empty is now “Ada”'], [], []))

    def test_a_text_both_screens_have_is_neither_gone_nor_new(self) -> None:
        self.assertEqual(self.said([row('Home', 100), row('Learn', 200)], [row('Learn', 240), row('Home', 100)]), ([], [], []))
        self.assertEqual(self.said([row('Home', 100)], [row('Home', 180, 'button')]), ([], [], []))   # a button now, elsewhere: the tree diff's
        self.assertEqual(self.line([row('Home', 100)], [row('Home', 180)]), 'the same text, laid out differently (2 lines)')

    def test_a_long_change_is_cut_to_a_line(self) -> None:
        self.assertEqual(self.line([row('Row %d' % i, 100 + 40 * i) for i in range(9)], [row('x' * 90, 100)]),
                         '“Row 0” is now “%s…”; gone: “Row 1”, “Row 2” and 6 more' % ('x' * 39))
        self.assertEqual(self.line([row('A', 100)], [row('A', 100), row('B', 200, 'button'), row('C', 300)]), 'new: “B”, “C”')


class Cover(unittest.TestCase):
    """an open sheet over a home screen that is still in the tree"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.moved = HOME[:4] + [row('A new topic', 300, x=120.0)] + HOME[4:]

    def side(self, name: str, home: list, compose=None, rows=None) -> Path:
        """a run's bundle: home, then the sheet. `compose` makes the sheet's picture from the two drawings"""
        under, top = draw(home[1:]), draw(SHEET)
        shots = {'home': under, 'compose': compose(under, top) if compose else top}
        b = bundle(self.root / name, {'home': home, 'compose': rows or home + SHEET})
        j = json.loads((b / 'bundle.json').read_text())
        for cp in j['checkpoints']:
            cp['image'] = 'cp/%s.png' % cp['id']
            (b / cp['image']).write_bytes(png(shots[cp['id']]))
        (b / 'bundle.json').write_text(json.dumps(j))
        return b

    def compare(self, base: Path, head: Path) -> tuple[dict, dict]:
        """(the classes by checkpoint, the sheet's entry)"""
        out = self.root / 'out'
        self.assertEqual(D.main(['--base', str(base), '--head', str(head), '--out', str(out)]), 0)
        states = json.loads((out / 'diff.json').read_text())['states']
        return {s['head']['name']: s['class'] for s in states}, next(s for s in states if s['head']['name'] == 'compose')

    def test_rows_fully_covered_by_a_sheet_are_not_a_change_there(self):
        got, sheet = self.compare(self.side('b', HOME), self.side('h', self.moved))
        self.assertEqual(got, {'home': 'changed', 'compose': 'unchanged'})   # the change is counted once, where it is in sight
        self.assertEqual(sheet['under'], [{'screen': 'Home', 'base': 'covered', 'head': 'covered', 'rows': {'base': 12, 'head': 13}}])
        said = 'Home is under this screen, fully covered: its rows are not compared here.'
        self.assertIn('Compose: ' + said, (self.root / 'out/index.html').read_text())
        self.assertIn('nothing. ' + D.md(said), (self.root / 'out/summary.md').read_text())

    def test_the_sheets_own_change_is_all_that_is_listed(self):
        rows = self.moved + [SHEET[0], row('What is up?', 200, 'field', x=300.0)]
        got, sheet = self.compare(self.side('b', HOME), self.side('h', self.moved, rows=rows))
        self.assertEqual(got['compose'], 'changed')
        self.assertEqual(sheet['text'], {'added': ['What is up?'], 'removed': ['What is new?']})

    def test_a_sheet_that_leaves_part_of_the_screen_in_sight_sets_nothing_aside(self):
        # its top edge cuts through the first row: that row's centre is covered, the top of its letters is not
        def cut(under, top):
            return under[:99] + top[99:]
        got, sheet = self.compare(self.side('b', HOME, cut), self.side('h', self.moved, cut))
        self.assertEqual(got['compose'], 'changed')
        self.assertNotIn('under', sheet)
        whole = self.compare(self.side('wb', HOME), self.side('wh', self.moved))   # the same trees, the sheet over all of it
        self.assertEqual(whole[0]['compose'], 'unchanged')

    def test_a_strip_in_sight_right_under_the_screens_own_status_bar_counts(self) -> None:
        under = draw([row('The title of the screen below', 42), *HOME[1:]])
        top = under[:56] + draw(SHEET)[56:]   # the sheet leaves the lower screen's first row in sight
        self.assertEqual(C.look(under, top, S.PAD_STATUS_BAR_PT), 'shows')
        self.assertEqual(C.look(under, top, S.STATUS_BAR_PT), 'covered')   # on a phone that strip is the status bar's

    def test_each_pair_of_pictures_is_read_below_that_screens_own_status_bar(self) -> None:
        def state(order: int, bar: int) -> S.State:
            rows = S.norm_rows([row('Home', 200)])
            return S.State(key=str(order), name=str(order), label=str(order), order=order, rows=rows, bar=bar)
        with mock.patch.object(C, 'look', return_value=None) as look:
            C.under(state(1, S.PAD_STATUS_BAR_PT), state(1, 0), [(state(0, S.PAD_STATUS_BAR_PT), state(0, 0))])
        self.assertEqual([c.args[2] for c in look.call_args_list], [S.PAD_STATUS_BAR_PT, 0])

    def test_a_sheet_that_turned_see_through_shows_up_with_equal_trees(self):
        got, sheet = self.compare(self.side('b', HOME), self.side('h', HOME, lambda under, top: mix(under, top, 0.05)))
        self.assertEqual(got, {'home': 'unchanged', 'compose': 'changed'})
        self.assertEqual((sheet['under'][0]['base'], sheet['under'][0]['head']), ('covered', 'shows'))
        self.assertIn('Post number 3', sheet['text']['added'])
        self.assertIn('fully covered before, in sight after', (self.root / 'out/index.html').read_text())

    def test_a_sheet_that_no_longer_covers_shows_up_with_equal_trees(self):
        for name, compose in (('half open', lambda under, top: under[:437] + top[437:]), ('gone', lambda under, top: under)):
            with self.subTest(name):
                got, sheet = self.compare(self.side(name + 'b', HOME), self.side(name + 'h', HOME, compose))
                self.assertEqual(got['compose'], 'changed')
                self.assertEqual((sheet['under'][0]['base'], sheet['under'][0]['head']), ('covered', 'shows'))
        self.assertEqual(self.compare(self.root / 'goneh', self.root / 'goneb')[1]['under'][0]['base'], 'shows')

    def test_a_new_name_on_a_row_in_sight_counts_though_the_pictures_are_the_same(self):
        named = HOME[:4] + [dict(HOME[4], label='Post 3 of 12')] + HOME[5:]
        head = self.side('h', named, lambda under, top: under)
        (head / 'cp/compose.png').write_bytes(png(draw(HOME[1:])))
        (head / 'cp/home.png').write_bytes(png(draw(HOME[1:])))
        got, _ = self.compare(self.side('b', HOME, lambda under, top: under), head)
        self.assertEqual(got, {'home': 'changed', 'compose': 'changed'})

    def test_what_the_pictures_cannot_prove_counts(self):
        def photo(under, top):   # a sheet with a pattern of its own all over: it may be frosted glass
            return [bytearray(v - (x // 3 * 7 + y // 3 * 5) % 5 for x, v in enumerate(line)) for y, line in enumerate(top)]
        self.assertEqual(self.compare(self.side('pb', HOME, photo), self.side('ph', self.moved, photo))[0]['compose'], 'changed')
        base = self.side('b', HOME)
        for name, spoil in (('none', lambda data: b''), ('head', lambda data: data[:20]), ('half', lambda data: data[:len(data) // 2])):
            with self.subTest(name):
                shot = self.side(name, self.moved) / 'cp/compose.png'
                shot.write_bytes(spoil(shot.read_bytes()))
                self.assertEqual(self.compare(base, self.root / name)[0]['compose'], 'changed')

    def test_a_tree_cut_at_its_last_row_still_holds_the_screen(self):
        keys = [dict(row('key %d' % i, 700, x=float(i)), keyboard=True) for i in range(C.TREE_ROWS_MAX)]

        def cut(home):   # reading order, and no more rows than look lists: the home's last row falls off
            return sorted(home + SHEET + keys, key=lambda r: r['c'][1])[:C.TREE_ROWS_MAX]
        got, sheet = self.compare(self.side('b', HOME, rows=cut(HOME)), self.side('h', self.moved, rows=cut(self.moved)))
        self.assertEqual(got, {'home': 'changed', 'compose': 'unchanged'})
        self.assertEqual(sheet['under'][0]['rows'], {'base': 11, 'head': 12})


if __name__ == '__main__':
    unittest.main()
