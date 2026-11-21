"""lab 5 r15: explore returns through the screen graph (no relaunch), hit test, error text, bars-only pixel checks."""
from _scratch import scratch_dir
import tempfile
import unittest
from pathlib import Path

import frostline_explore as X
from tests.test_explore_r14 import node, png, rgba, paint


def tabs(sel):
    return [node(90 + k, t, [20 + 120 * k, 800, 100, 50], '_UITabButton', True) for k, t in enumerate(('Feeds', 'Saved', 'More'))]


class TabApp:
    """three tabs; Feeds > Article (a back control) ; More > Settings sheet (covers More, has Done) > Error Log (back control).
    relaunch is counted. hit: the tree carries hit / hit_by when asked with --hit."""
    def __init__(self, hit=True):
        self.at, self.calls, self.hit, self.relaunches = 'Feeds', [], hit, 0
        back = lambda i: node(i, 'Back', [16, 62, 60, 44], '_UIButtonBarButton', True, id='BackButton')
        more = [node(0, 'More', [150, 60, 100, 30]), node(1, 'Settings', [20, 200, 300, 44], 'UIButton', True)]
        self.trees = {
            'Feeds': [node(0, 'Feeds', [150, 60, 100, 30]), node(1, 'Article one', [20, 200, 300, 44], 'UITableViewCell')] + tabs(0),
            'Saved': [node(0, 'Saved', [150, 60, 100, 30]), node(1, 'Nothing saved', [20, 300, 300, 30])] + tabs(1),
            'More': more + tabs(2),
            'Article': [back(5), node(0, 'Article one', [100, 60, 200, 30]), node(1, 'Body text here', [20, 200, 300, 200])],
            'Sheet': [dict(n, hit=False, hit_by=40) for n in more + tabs(2)] + [
                node(40, 'Settings', [0, 100, 402, 774], 'UISheet'), node(41, 'Error Log', [20, 220, 300, 44], 'UITableViewCell', p=40),
                node(42, 'Done', [330, 110, 60, 40], 'UIButton', True, p=40)],
            'Log': [back(5), node(0, 'Error Log', [100, 60, 200, 30]), node(1, 'Daring Fireball: The request timed out.', [20, 200, 360, 40])]}
        self.go = {('Feeds', 'Article one'): 'Article', ('More', 'Settings'): 'Sheet', ('Sheet', 'Error Log'): 'Log', ('Sheet', 'Done'): 'More',
                   ('Article', 'Back'): 'Feeds', ('Log', 'Back'): 'Sheet'}

    def __call__(self, argv, timeout=120):
        self.calls.append(argv)
        v = argv[0]
        if v == 'ui-tree':
            if '--hit' in argv and not self.hit:
                return {'ok': False, 'error': 'error', 'message': 'unrecognized arguments: --hit'}
            nodes = [dict({'hit': True}, **n) for n in self.trees[self.at]]
            return {'ok': True, 'nodes': nodes if self.hit else [{k: x for k, x in n.items() if k not in ('hit', 'hit_by')} for n in nodes]}
        if v == 'tap':
            x, y = float(argv[1]), float(argv[2])
            under = [n for n in self.trees[self.at] if n.get('hit') is not False and n['f'][0] <= x <= n['f'][0] + n['f'][2] and n['f'][1] <= y <= n['f'][1] + n['f'][3]]
            lab = under[-1]['label'] if under else None
            to = lab if lab in ('Feeds', 'Saved', 'More') and under[-1]['cls'] == '_UITabButton' else self.go.get((self.at, lab))
            moved = bool(to and to != self.at)
            self.at = to or self.at
            return {'ok': True, 'settled': True, 'effect': {'screen_changed': moved, 'tree_changed': moved, 'covered': False}, 'settle_ms': 300}
        if v == 'relaunch':
            self.relaunches += 1
            self.at = 'Feeds'
            return {'ok': True}
        if v == 'screenshot':
            w, h = 402, 874
            px = rgba(w, h)
            for n in self.trees[self.at]:   # every uncovered label is drawn as stripes, so only covered ones are flat
                if n.get('hit') is not False and n['f'][3] <= 60:
                    f = [int(c) for c in n['f']]
                    paint(px, w, f[0], f[1], f[0] + f[2], f[1] + f[3], lambda x, y: (0, 0, 0, 255) if (x // 3) % 2 else (255, 255, 255, 255))
            Path(argv[2]).write_bytes(png(w, h, bytes(px)))
            return {'ok': True, 'w': w, 'h': h}
        if v == 'stats':
            return {'ok': True, 'app': {'cpu_pct': 5.0, 'rss_mb': 500}, 'display': {}}
        if v == 'logs':
            return {'ok': True, 'cursor': 1, 'lines': []}
        if v in ('back', 'swipe'):
            return {'ok': False, 'error': 'timeout'}
        return {'ok': True, 'still': True, 'up_s': 1.0}


class Graph(unittest.TestCase):
    def crawl(self, hit=True):
        app = TabApp(hit)
        out = X.Explorer(app, scratch_dir(), 'Tabs', screens=12, minutes=5).run()
        return app, out

    def test_reaches_depth_three_without_a_relaunch(self):
        app, out = self.crawl()
        titles = {s['title'] for s in out['screens']}
        self.assertEqual(out['counts']['screens'], 6, titles)
        self.assertEqual((app.relaunches, out['run']['relaunches']), (0, 0))
        self.assertEqual(out['run']['max_depth'], 3)
        self.assertTrue(out['run']['hit_test'])
        self.assertTrue(out['counts']['moves'].get('route'))
        self.assertFalse([c for c in app.calls if c[0] == 'back'])   # no blind edge swipe while a way back is on screen

    def test_tab_items_are_walked_once(self):
        app, out = self.crawl()
        taps = [s['label'] for s in out['steps'] if s['kind'] == 'tap']
        self.assertEqual(taps.count('Saved'), 1)
        self.assertEqual(taps.count('More'), 1)

    def test_error_text_found_and_covered_nodes_not_judged(self):
        app, out = self.crawl()
        err = [f for f in out['findings'] if f['detector'] == 'error-text']
        self.assertEqual([f['evidence']['match'] for f in err], ['timed out'])   # not the "Error Log" row or title
        self.assertEqual(err[0]['confidence'], 'high')
        self.assertFalse([f for f in out['findings'] if f['detector'] in ('text-not-drawn', 'empty-button')])

    def test_without_hit_field_falls_back_and_stays_quiet_outside_bars(self):
        app, out = self.crawl(hit=False)
        self.assertFalse(out['run']['hit_test'])
        self.assertEqual(sum(1 for c in app.calls if c[0] == 'ui-tree' and '--hit' in c), 1)
        self.assertFalse([f for f in out['findings'] if f['detector'] == 'text-not-drawn' and f['f'][1] < 780 and f['f'][1] > 110])

    def test_weak_error_words_need_running_text(self):
        got = X.detect_tree([node(0, 'Error Log', [0, 200, 300, 40], 'UITableViewCell'), node(1, 'Errors', [0, 60, 100, 30]),
                             node(2, 'The import failed for 3 feeds', [0, 300, 300, 30]), node(3, 'Try Again', [0, 400, 100, 40], 'UIButton', True),
                             node(4, 'the mission failed to launch', [0, 500, 300, 30], 'WKWebElement')])
        self.assertEqual([(f['evidence']['match'].lower(), f['confidence']) for f in got], [('failed', 'low'), ('try again', 'medium')])

    def test_row_is_one_candidate_and_a_skipped_label_bans_its_row(self):
        import re
        nodes = [node(0, '', [16, 200, 370, 50], 'UITableViewCell'), node(1, 'Error Log', [30, 210, 200, 30], 'UIButton', True),
                 node(2, '', [16, 260, 370, 50], 'UITableViewCell', button=True), node(3, 'Delete account', [30, 270, 200, 30], 'UIButton', True)]
        picked, skipped, over = X.candidates(nodes, re.compile(X.SKIP, re.I))
        self.assertEqual([c['label'] for c in picked], ['Error Log'])
        self.assertEqual(skipped, ['Delete account'])

    def test_hidden_bar_is_not_reported_without_hit(self):
        img = X.Image(402, 874, bytes(rgba(402, 874)))
        nodes = [node(k, t, [20 + 120 * k, 820, 80, 16]) for k, t in enumerate(('Home', 'Map', 'Tickets'))]
        self.assertEqual(X.detect_pixels(img, nodes, 874, False), [])
        self.assertEqual(len(X.detect_pixels(img, nodes, 874, True)), 3)


class SignIn(unittest.TestCase):
    def test_sign_in_precedes_crawl_and_skips_when_already_signed_in(self):
        app = TabApp()
        signed_in = False
        calls = []

        def call(argv, **kwargs):
            nonlocal signed_in
            calls.append(argv[0])
            if argv[0] == 'find':
                return {'ok': signed_in}
            if argv[0] == 'flow':
                signed_in = True
                return {'ok': True}
            return app(argv, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            explorer = X.Explorer(call, directory, 'test', depth=0, sign_in=['flow', 'login.yaml'], signed_in='Feeds')
            result = explorer.run()
            self.assertEqual(result['counts']['screens'], 1)
            self.assertEqual(calls[:4], ['up', 'find', 'flow', 'find'])
            self.assertTrue(explorer.ensure_signed_in())
            self.assertEqual(calls.count('flow'), 1)

    def test_sign_in_failure_ends_the_device_before_crawling(self):
        calls = []

        def call(argv, **kwargs):
            calls.append(argv[0])
            # An incomplete sign-in flow may itself report success.
            return {'ok': argv[0] in ('up', 'flow', 'down')}

        with tempfile.TemporaryDirectory() as directory:
            explorer = X.Explorer(call, directory, 'test', sign_in=['flow', 'login.yaml'], signed_in='Feeds')
            result = explorer.run()
            self.assertEqual(result['run']['stop'], 'sign-in failed')
            self.assertEqual(result['counts']['screens'], 0)
            self.assertEqual(calls, ['up', 'find', 'flow', 'find', 'down'])

if __name__ == '__main__':
    unittest.main()
