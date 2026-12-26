"""review/map: the state-map crawler and what a page does with a map, on a fake device that serves real recorded screens.

The fixtures in testdata/map are one ParityLab session (kit 4.38.48, 2026-12-21): for each of three screens, what
`frostline look --only all --all-labels --json` said, and the rows a flow's observe step wrote for the same screen
(`frostline test flow --observe`). A crawl of the fake device and a review bundle made from the observe rows must name the
three screens with the same keys, and review/preview/diff.py must find them unchanged.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'map'))
sys.path.insert(0, str(HERE.parent / 'preview'))
import diff as D      # noqa: E402
import map as M       # noqa: E402
import play as P      # noqa: E402
import states as S    # noqa: E402

FIX = HERE / 'testdata' / 'map'
SCREENS = ('home', 'tabs', 'inbox')


def look_of(name: str) -> dict:
    return json.loads((FIX / (name + '.look.json')).read_text())


class FakeScene:
    def ready(self, timeout=30):
        return True

    def catchup(self):
        return [({'scene': 1, 'w': 402, 'h': 874}, b''), ({'tag': 'snapshot', 'fls1': 1}, b'snap')]

    def between(self, a, b):
        return [({'tag': 'commit', 'fls1': 2}, b'c')]

    def quiet(self, since, cap=6.0):
        return since, True

    def close(self):
        pass


class Fake:
    """a device as the crawler sees it: screens by name, each a recorded `look` reply, and what a tap at a point, the back key,
    a drag and a relaunch do. A screen may scroll: its rows move up by the drag, less the touch slop, within its range"""

    def __init__(self, screens: dict, taps: dict, back: dict, root: str, scroll: dict | None = None):
        self.screens, self.taps, self.backs, self.root = screens, taps, back, root
        self.scrolls = scroll or {}
        self.at, self.offset = root, 0.0
        self.calls = self.relaunches = self.scenes = 0

    def _look(self) -> dict:
        j = json.loads(json.dumps(self.screens[self.at]))
        if self.offset:
            lo_fixed = self.scrolls[self.at].get('fixed_below', 0)
            rows = []
            for r in j['rows']:
                if r['c'][1] < S.status_bar(j) or r['c'][1] < lo_fixed:
                    rows.append(r)
                    continue
                y = r['c'][1] - self.offset
                if lo_fixed <= y <= j['h']:
                    rows.append({**r, 'c': [r['c'][0], y]})
            labels = []
            for lab in j['labels']:
                y = lab['y'] - (self.offset if lab['y'] >= max(S.status_bar(j), lo_fixed) else 0)
                if lab['y'] < lo_fixed or lo_fixed <= y <= j['h']:
                    labels.append({**lab, 'y': y})
            j['rows'], j['labels'] = rows, labels
        else:
            j['rows'] = [r for r in j['rows'] if r['c'][1] <= j['h']]
            j['labels'] = [lab for lab in j['labels'] if lab['y'] <= j['h']]
        return j

    def look(self):
        self.calls += 1
        return M.screen_of(self._look())

    def tap(self, x, y):
        self.calls += 1
        if y < S.status_bar(self.screens[self.at]) - 9 and self.at in self.scrolls:      # the status bar: scroll to the top
            self.offset = 0.0
            return
        near = [lab for lab in self._look()['labels'] if abs(lab['x'] - x) <= lab.get('w', 44) / 2 and abs(lab['y'] - y) <= lab.get('h', 44) / 2]
        if near:
            lab = min(near, key=lambda lab: abs(lab['x'] - x) + abs(lab['y'] - y))
            to = self.taps.get((self.at, lab.get('id') or lab['label']))
            if to:
                self.at, self.offset = to, 0.0

    def key(self, k):
        self.calls += 1
        if k == 'back' and self.at in self.backs:
            self.at, self.offset = self.backs[self.at], 0.0

    def type(self, text):
        self.calls += 1

    def drag(self, x, y1, y2):
        self.calls += 1
        sc = self.scrolls.get(self.at)
        if sc:
            d = (y1 - y2)
            d = d - sc['slop'] if d > 0 else d + sc['slop']
            self.offset = max(0.0, min(sc['max'], self.offset + d))

    fling = drag

    def relaunch(self, clear=False):
        self.calls += 1
        self.relaunches += 1
        self.at, self.offset = self.root, 0.0

    def picture(self, path):
        pass

    def scene(self):
        self.scenes += 1
        return FakeScene()

    def facts(self):
        return {'id': 'iphone-17'}, 'frostline 4.38.48'

    def run(self, *argv, **kw):
        return {'ok': True}


def args(out: Path, **kw) -> argparse.Namespace:
    a = dict(app='ParityLab', out=str(out), device='fake', up=False, budget=120.0, from_map=None, depth=3, actions=0,
             priority=None, pictures=False, clear_state=False, ignore=None)
    a.update(kw)
    return argparse.Namespace(**a)


def parity() -> Fake:
    """ParityLab's home, its Tabs probe and that probe's Inbox tab, as recorded. Every other route goes nowhere"""
    screens = {n: look_of(n) for n in SCREENS}
    taps = {('home', 'parity.route.tabs'): 'tabs', ('tabs', 'parity.tabs.item.inbox'): 'inbox'}
    for n in ('tabs', 'inbox'):
        for lab in screens[n]['labels']:
            if lab.get('id') == 'parity.nav.home':
                taps[(n, 'parity.nav.home')] = 'home'
    return Fake(screens, taps, {'tabs': 'home', 'inbox': 'home'}, 'home')


def bundle_of(root: Path) -> Path:
    """a review bundle (FORMAT.md) whose checkpoints are the observe rows of the three screens, as pack.py writes them"""
    (root / 'cp').mkdir(parents=True)
    cps = []
    for i, n in enumerate(SCREENS):
        o = json.loads((FIX / (n + '.observe.json')).read_text())
        (root / 'cp' / (n + '.tree.json')).write_text(json.dumps({'w': o['w'], 'h': o['h'], 'rows': o['rows']}))
        cps.append({'id': n, 'label': n.capitalize(), 'step': str(i + 1), 'tree': 'cp/%s.tree.json' % n})
    (root / 'bundle.json').write_text(json.dumps({'format': 'frostline.review/1', 'checkpoints': cps, 'actions': [],
                                                  'flow': {'result': 'passed', 'declared': [{'id': n} for n in SCREENS]},
                                                  'app': {'name': 'ParityLab'}, 'source': {'revision': 'r'}}))
    return root


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def crawl(self, dev, out='m', **kw) -> dict:
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            return M.Crawl(args(self.root / out, **kw), dev).run()


class CrawlAndBundle(Base):
    def test_a_crawl_and_a_flow_bundle_give_one_screen_one_key(self):
        m = self.crawl(parity())
        keys = {n['key'] for n in m['nodes']}
        bundle = S.load(bundle_of(self.root / 'b'))
        crawled = S.load(self.root / 'm')
        self.assertEqual(crawled.source, 'map')
        by_name = {s.name: s.key for s in bundle.states}
        for n in SCREENS:
            self.assertIn(by_name[n], keys, n)                 # each checkpoint's key is a crawled node's
        self.assertEqual({s.key for s in crawled.states}, keys)   # states.load_map recomputes the key the crawler wrote
        out = self.root / 'out'
        self.assertEqual(D.main(['--base', str(self.root / 'b'), '--head', str(self.root / 'm'), '--out', str(out)]), 0)
        d = json.loads((out / 'diff.json').read_text())
        self.assertEqual(d['summary']['unchanged'], 3)
        self.assertEqual(d['summary']['changed'] + d['summary']['removed'], 0)

    def test_the_map_names_each_edge_and_the_back_key(self):
        m = self.crawl(parity())
        home = S.tree_hash(S.norm_rows(look_of('home')['rows']))
        tabs = next(e['to'] for e in m['edges'] if e['input'].get('target') == {'id': 'parity.route.tabs'})
        self.assertEqual(m['root'], home)
        self.assertNotEqual(tabs, home)
        self.assertTrue(any(e['from'] == tabs and e['input'] == {'verb': 'key', 'key': 'back'} and e['to'] == home
                            for e in m['edges']))
        self.assertTrue((self.root / 'm' / 'SHA256SUMS').is_file())


class Counter(Fake):
    """ParityLab's routes print how often they were opened ("route=tabs#2"): text that changes on its own"""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.opened = 0

    def tap(self, x, y):
        was = self.at
        super().tap(x, y)
        if self.at == 'tabs' and was != 'tabs':
            self.opened += 1

    def _look(self):
        j = super()._look()
        for r in j['rows'] + j['labels']:
            if (r.get('label') or '').startswith('route=tabs#'):
                r['label'] = 'route=tabs#%d' % max(1, self.opened)
        return j


class Ignore(Base):
    def dev(self):
        d = parity()
        c = Counter(d.screens, d.taps, d.backs, d.root)
        return c

    def test_text_that_changes_on_its_own_is_left_out_with_the_diff_s_own_ignore(self):
        d = self.dev()
        d.at, d.opened = 'tabs', 2
        again = d.look()                                          # Tabs opened a second time
        first = look_of('tabs')
        self.assertNotEqual(P.key_of(first), P.key_of(again))
        self.assertEqual(P.key_of(first, [__import__('re').compile('#[0-9]+')]), P.key_of(again, [__import__('re').compile('#[0-9]+')]))
        m = self.crawl(self.dev(), out='b', ignore=['#[0-9]+'])
        self.assertEqual(len(m['nodes']), 3)
        self.assertEqual(m['key']['ignore'], ['#[0-9]+'])
        out = self.root / 'out'
        self.assertEqual(D.main(['--base', str(bundle_of(self.root / 'bb')), '--head', str(self.root / 'b'), '--out', str(out),
                                 '--ignore', '#[0-9]+']), 0)
        self.assertEqual(json.loads((out / 'diff.json').read_text())['summary']['unchanged'], 3)


class Recrawl(Base):
    def test_an_unchanged_app_keeps_every_node_and_edge_with_one_relaunch_and_no_scene(self):
        first = self.crawl(parity())
        dev = parity()
        again = self.crawl(dev, out='m2', from_map=str(self.root / 'm'))
        c = again['crawl']
        self.assertEqual(c['nodes_kept'], len(first['nodes']))
        self.assertEqual(c['nodes_changed'] + c['nodes_new'], 0)
        self.assertEqual(c['edges_kept'], len(first['edges']))
        self.assertEqual((c['relaunches'], dev.scenes), (1, 0))
        self.assertEqual({n['key'] for n in again['nodes']}, {n['key'] for n in first['nodes']})
        self.assertEqual(sorted(json.dumps(e['input'], sort_keys=True) for e in again['edges']),
                         sorted(json.dumps(e['input'], sort_keys=True) for e in first['edges']))

    def test_a_changed_screen_is_crawled_again_from_where_it_is_found(self):
        self.crawl(parity())
        dev = parity()
        inbox = dev.screens['inbox']
        for r in inbox['rows'] + inbox['labels']:
            if r.get('label') == 'Inbox Pane':
                r['label'] = 'Inbox, now with mail'
        again = self.crawl(dev, out='m2', from_map=str(self.root / 'm'))
        c = again['crawl']
        self.assertEqual(c['nodes_changed'], 1)
        self.assertEqual(c['edges_replayed'], 1)
        self.assertEqual(dev.scenes, 1)                          # opened once, at the change
        new = S.tree_hash(S.norm_rows(inbox['rows']))
        self.assertIn(new, {n['key'] for n in again['nodes']})
        self.assertTrue(any(e['to'] == new and e.get('transition') for e in again['edges']))


def list_screen(n: int = 30) -> dict:
    """a list of n buttons under a fixed title, 60 points apart: most of it below the screen"""
    rows, labels = [{'role': 'text', 'label': 'Catalog', 'c': [201, 80]}], [{'label': 'Catalog', 'role': 'text', 'x': 201, 'y': 80}]
    for i in range(n):
        y = 140 + 60 * i
        rows.append({'role': 'button', 'label': 'Item %d' % i, 'c': [201, y]})
        labels.append({'label': 'Item %d' % i, 'role': 'button', 'id': 'item.%d' % i, 'x': 201, 'y': y, 'w': 300, 'h': 50,
                       'button': True})
    return {'w': 402, 'h': 874, 'rows': rows, 'labels': labels}


def detail(i: int) -> dict:
    return {'w': 402, 'h': 874, 'rows': [{'role': 'text', 'label': 'Detail %d' % i, 'c': [201, 200]}],
            'labels': [{'label': 'Detail %d' % i, 'role': 'text', 'x': 201, 'y': 200}]}


class Scroll(Base):
    def dev(self):
        screens = {'list': list_screen(), **{'d%d' % i: detail(i) for i in range(30)}}
        taps = {('list', 'item.%d' % i): 'd%d' % i for i in range(30)}
        return Fake(screens, taps, {'d%d' % i: 'list' for i in range(30)}, 'list',
                    scroll={'list': {'max': 140 + 60 * 29 + 30 - 874, 'slop': 10, 'fixed_below': 110}})

    def test_a_list_is_one_node_and_the_controls_it_reveals_are_its_edges(self):
        m = self.crawl(self.dev(), depth=1)
        lst = m['root']
        node = next(n for n in m['nodes'] if n['key'] == lst)
        self.assertEqual(node['scroll']['range'], [0, 140 + 60 * 29 + 30 - 874])
        self.assertEqual(node['scroll']['slop_pt'], 10)
        self.assertEqual(len(m['nodes']), 31)                     # the list, and each detail: no node for a scrolled list
        last = next(e for e in m['edges'] if e['input'].get('target') == {'id': 'item.29'})
        self.assertGreater(last['input']['scroll'], 0)

    def test_a_page_finds_a_scrolled_list_and_taps_what_it_shows_there(self):
        self.crawl(self.dev(), depth=1)
        mp = P.MapPlay.load(self.root / 'm')
        dev = self.dev()
        dev.drag(201, 600, 300)                                   # 290 points, after the slop
        place = mp.locate(dev.look())
        self.assertIsNotNone(place)
        self.assertAlmostEqual(place.offset, 290, delta=1)
        y = 140 + 60 * 10 - 290                                   # Item 10 on the screen now
        ans = mp.tap(place, 201, y)
        self.assertEqual(ans.kind, 'edge')
        self.assertEqual(ans.edge['input']['target'], {'id': 'item.10'})
        self.assertEqual(mp.scroll(place, 10_000).to.offset, 140 + 60 * 29 + 30 - 874)   # a scroll stops at the end


class FieldsAndPriority(Base):
    def test_a_text_field_is_live_only_by_the_kit_role_and_the_page_answers_its_tap(self):
        s = list_screen(3)
        s['rows'].append({'role': 'field', 'label': 'Email', 'c': [201, 500]})
        s['labels'].append({'label': 'Email', 'role': 'field', 'x': 201, 'y': 500, 'w': 300, 'h': 40})
        s['rows'].append({'role': 'field', 'label': M.SECURE_LABEL, 'c': [201, 560]})
        s['labels'].append({'label': M.SECURE_LABEL, 'role': 'field', 'x': 201, 'y': 560, 'w': 300, 'h': 40})
        m = self.crawl(Fake({'list': s}, {}, {}, 'list'), depth=0)
        free = m['nodes'][0]['free_text']
        self.assertEqual([f['role'] for f in free], ['field', 'field'])
        self.assertEqual([f['secure'] for f in free], [False, True])
        self.assertTrue(all(f['live_only'] for f in free))
        self.assertEqual(len(m['missing']), 2)
        self.assertFalse(any(e['input'].get('target', {}).get('label') == 'Email' for e in m['edges']))   # never tapped
        ans = P.MapPlay.load(self.root / 'm').tap(P.Place(m['root']), 201, 500)
        self.assertEqual(ans.kind, 'field')

    def test_the_controls_visitors_tap_most_go_first(self):
        log = self.root / 'visit.json'
        log.write_text(json.dumps({'rows': [{'kind': 'tap', 'target': {'id': 'item.2'}}] * 3 +
                                   [{'kind': 'tap', 'target': {'id': 'item.1'}}]}))
        m = self.crawl(Fake({'list': list_screen(3)}, {}, {}, 'list'), depth=0, priority=[str(log)])
        order = [e['input']['target']['id'] for e in m['edges'] if e['input']['verb'] == 'tap']
        self.assertEqual(order, ['item.2', 'item.1', 'item.0'])

    def test_an_unmapped_control_is_a_miss_and_plain_text_stays(self):
        m = self.crawl(Fake({'list': list_screen(3)}, {}, {}, 'list'), depth=0, actions=1)
        mp = P.MapPlay.load(self.root / 'm')
        here = P.Place(m['root'])
        self.assertEqual(mp.tap(here, 201, 80).kind, 'stay')     # the title
        self.assertEqual(mp.tap(here, 201, 260).why, 'unmapped-control')



def on_an_ipad(name: str, tabs: tuple[str, ...], items: int = 0) -> dict:
    """an iPad's screen as iOS 26 lays it out: the clock 12 points down, the tabs 45, where an iPhone's status bar still is"""
    rows = [{'role': 'text', 'label': '9:41 AM', 'c': [40, 12]}, {'role': 'text', 'label': name, 'c': [100, 100]}]
    rows += [{'role': 'tab', 'label': t, 'c': [300 + 80 * i, 45]} for i, t in enumerate(tabs)]
    rows += [{'role': 'button', 'label': '%s %d' % (name, i), 'c': [410, 200 + 60 * i]} for i in range(items)]
    labels = [{'label': r['label'], 'role': r['role'], 'x': r['c'][0], 'y': r['c'][1], 'w': 70, 'h': 36, 'button': r['role'] == 'button'} for r in rows]
    return {'w': 820, 'h': 1180, 'rows': rows, 'labels': labels}


class OnAnIPad(Base):
    TABS = ('Home', 'Learn', 'Settings')

    def dev(self) -> Fake:
        return Fake({t: on_an_ipad(t, self.TABS, 30 if t == 'Home' else 0) for t in self.TABS}, {(a, b): b for a in self.TABS for b in self.TABS if a != b}, {}, 'Home',
                    scroll={'Home': {'max': 200 + 60 * 29 + 30 - 1180, 'slop': 10, 'fixed_below': 60}})

    def test_the_tabs_at_the_top_of_an_ipad_are_found_and_tapped(self) -> None:
        m = self.crawl(self.dev())
        self.assertEqual(len(m['nodes']), 3)                      # an iPhone's status bar, 59 points, would hide them: one
        home = m['root']
        self.assertEqual({e['input']['target']['label'] for e in m['edges'] if e['from'] == home and e['input']['verb'] == 'tap' and e['to'] != home}, {'Learn', 'Settings'})
        self.assertEqual(m['key']['status_bar_pt'], S.PAD_STATUS_BAR_PT)
        crawled = S.load(self.root / 'm')                         # the comparison comes to the same names
        self.assertEqual({s.key for s in crawled.states}, {n['key'] for n in m['nodes']})

    def test_a_page_of_the_map_shows_them_too_also_over_a_scrolled_list(self) -> None:
        self.crawl(self.dev(), depth=1)
        mp = P.MapPlay.load(self.root / 'm')
        dev = self.dev()
        dev.drag(410, 800, 500)
        place = mp.locate(dev.look())
        self.assertIsNotNone(place)
        self.assertAlmostEqual(place.offset, 290, delta=1)
        ans = mp.tap(place, 380, 45)                              # the tab Learn stands still while the list moves
        self.assertEqual((ans.kind, ans.edge['input']['target']['label']), ('edge', 'Learn'))

    def test_a_phone_on_its_side_has_no_status_bar(self) -> None:
        turned = {'w': 874, 'h': 402, 'rows': [{'role': 'button', 'label': 'Done', 'c': [800, 24]}]}
        self.assertEqual([r['label'] for r in M.controls(turned)], ['Done'])
        self.assertEqual(M.controls({**turned, 'w': 402, 'h': 874}), [])   # upright it is the status bar's


def with_labels(tree: dict) -> dict:
    """a tree as `look` says it: its rows, and a label with a frame for each"""
    return {**tree, 'labels': [{**({'id': r['id']} if r.get('id') else {}), 'label': r['label'], 'role': r.get('role') or 'text', 'x': r['c'][0], 'y': r['c'][1],
                                'w': (r.get('size') or [44, 44])[0], 'h': (r.get('size') or [44, 44])[1], 'button': r.get('role') == 'button'} for r in tree['rows']]}


class Taps(Fake):
    """a device that remembers where it was tapped"""

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self.tapped: list[tuple[float, float]] = []

    def tap(self, x, y) -> None:
        self.tapped.append((x, y))
        super().tap(x, y)


class TheBarOfTheScreenThatIsShown(Base):
    """each place that asks how far the status bar reaches, on a screen where 59 points would be wrong"""

    def turned(self, items: int = 0) -> dict:
        """ParityLab turned on its side, as recorded (kit 4.38.48, 2026-12-21): Home and Reset stand at its top edge"""
        tree = json.loads((FIX / 'turned.tree.json').read_text())
        more = [{'role': 'button', 'label': 'Row %d' % i, 'c': [437, 150 + 60 * i], 'size': [700, 40]} for i in range(items)]
        return with_labels({**tree, 'rows': [r for r in tree['rows'] if not items or r['c'][1] < 100] + more})

    def crawler(self, dev: Fake) -> M.Crawl:
        c = M.Crawl(args(self.root / 'c'), dev)
        c.log = lambda msg: None
        return c

    def test_a_list_on_a_phone_s_side_goes_to_its_top_without_a_tap_on_the_app(self) -> None:
        reset = {'role': 'text', 'label': 'All is gone', 'c': [437, 200]}
        screens = {'turned': self.turned(9), 'gone': with_labels({'w': 874, 'h': 402, 'rows': [reset]})}
        dev = Taps(screens, {('turned', 'parity.nav.reset'): 'gone'}, {}, 'turned', scroll={'turned': {'max': 260, 'slop': 10, 'fixed_below': 100}})
        dev.tap(201, 12)                                          # where the status bar of an upright phone is
        self.assertEqual(dev.at, 'gone')
        dev.relaunch()
        dev.tapped.clear()
        c = self.crawler(dev)
        node, _ = c.record_node(dev.look(), [], scene=False)
        c.sweep(node, c.trees[node])
        self.assertIn('scroll', c.nodes[node])
        dev.drag(437, 280, 80)
        self.assertGreater(dev.offset, 0)
        self.assertTrue(c.to_rest(node))
        self.assertEqual((dev.at, dev.offset, dev.tapped), ('turned', 0.0, []))

    def test_an_upright_list_still_goes_to_its_top_by_the_status_bar(self) -> None:
        dev = Taps({'list': list_screen()}, {}, {}, 'list', scroll={'list': {'max': 1000, 'slop': 10, 'fixed_below': 110}})
        c = self.crawler(dev)
        node, _ = c.record_node(dev.look(), [], scene=False)
        c.sweep(node, c.trees[node])
        dev.drag(201, 800, 200)
        drags = c.stats['drags']
        self.assertTrue(c.to_rest(node))
        self.assertEqual((dev.offset, c.stats['drags'], dev.tapped[-1]), (0.0, drags, (201, 12)))

    def test_a_scrolled_ipad_list_shows_its_rows_up_to_the_ipad_s_bar(self) -> None:
        dev = Fake({'list': on_an_ipad('List', (), 40)}, {}, {}, 'list', scroll={'list': {'max': 1000, 'slop': 10}})
        root = self.crawl(dev, depth=0)['root']
        mp = P.MapPlay.load(self.root / 'm')
        place = P.Place(root, 395.0)                               # row 4, 440 points down the list, is 45 down the screen
        ans = mp.tap(place, 410, 45)
        self.assertEqual((ans.kind, ans.edge['input']['target']['label']), ('edge', 'List 4'))
        self.assertEqual(mp.tap(P.Place(root, 420.0), 410, 20).kind, 'stay')   # under the clock

    def test_a_row_the_list_reveals_at_an_ipad_s_top_is_a_control(self) -> None:
        c = self.crawler(parity())
        node, _ = c.record_node(M.screen_of(on_an_ipad('List', ())), [], scene=False)
        c.nodes[node]['scroll'] = {'content': [{'role': 'button', 'label': 'Pulled down', 'c': [410, 45]}, {'role': 'button', 'label': '9:41 AM', 'c': [40, 12]}]}
        self.assertEqual([r['label'] for r, _ in c.candidates(node)], ['Pulled down'])

    def test_a_visitor_s_missed_tap_reaches_the_top_of_a_turned_screen(self) -> None:
        import unittest.mock
        bare = with_labels({'w': 874, 'h': 402, 'rows': [{'role': 'text', 'label': 'Nothing to tap', 'c': [437, 200]}]})
        self.crawl(Fake({'bare': bare}, {}, {}, 'bare'), depth=0)
        dev = Taps({'bare': bare}, {}, {}, 'bare')
        with unittest.mock.patch.object(M.time, 'sleep'):
            M.visit(argparse.Namespace(map=str(self.root / 'm'), device='fake', visitor='person', seed=1, steps=60, out=None), dev=dev)
        top = [y for _, y in dev.tapped if y < S.STATUS_BAR_PT]
        self.assertGreater(len(top), 3)
        self.assertGreaterEqual(min(top), 10)

    def test_a_map_of_an_app_that_turns_the_screen_names_both_bars(self) -> None:
        up = with_labels({'w': 402, 'h': 874, 'rows': [{'role': 'button', 'label': 'Turn', 'c': [201, 300]}]})
        m = self.crawl(Fake({'up': up, 'turned': self.turned()}, {('up', 'Turn'): 'turned'}, {'turned': 'up'}, 'up'), depth=0)
        self.assertEqual((len(m['nodes']), m['key']['status_bar_pt']), (2, [0, S.STATUS_BAR_PT]))
        self.assertEqual({s.key for s in S.load(self.root / 'm').states}, {n['key'] for n in m['nodes']})


if __name__ == '__main__':
    unittest.main()
