"""lab 4 t93: board v2 step rules (parity-masks.json): regions, keep, image_regions, live labels, the gate's rules check,
and the shipped rules file."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('parity_board_m', Path(__file__).resolve().parents[1] / 'parity_board.py')
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)


def node(t, label, frame):
    return {'type': t, 'type_raw': t, 'label': label, 'frame': frame}


def png(path, box=None):
    from PIL import Image, ImageDraw
    im = Image.new('L', (P.W1, P.H1), 30)
    if box:
        ImageDraw.Draw(im).rectangle(box, fill=230)
    im.save(path)


def side(root, nodes, box):
    root.mkdir(parents=True)
    (root / '00-first.tree.json').write_text(json.dumps({'nodes': nodes}))
    png(root / '00-first.png', box)
    (root / 'steps.jsonl').write_text(json.dumps({'step': '00-first', 'do': 'launch', 'ok': True, 'png': '00-first.png',
                                                  'tree': '00-first.tree.json'}) + '\n')


class Rules(unittest.TestCase):
    def test_region_drops_inside_keeps_kept_and_masks_image_regions(self):
        rule = {'id': 'r', 'regions': [[0, 100, 402, 300]], 'keep': ["key '.*'"], 'image_regions': [[0, 100, 402, 50]]}
        nodes = [node('staticText', 'Groceries', [248, 223, 53, 14]), node('key', 'q', [5, 200, 39, 54]),
                 node('staticText', 'Title', [99, 450, 204, 76])]
        out, masks, n = P.apply_step_rules([rule], nodes)
        self.assertEqual([x['label'] for x in out], ['q', 'Title'])
        self.assertEqual(n, {'dropped': 1, 'live': 0})
        self.assertEqual(masks, [{'x': 0, 'y': 100, 'w': 402, 'h': 50}])

    def test_live_label_folds_numbers_and_masks_its_frame(self):
        rule = {'id': 'l', 'live_labels': ['Monthly Active Users, [\\d,.]+']}
        a, ma, _ = P.apply_step_rules([rule], [node('staticText', 'Monthly Active Users, 269,928', [16, 642, 370, 52])])
        b, mb, _ = P.apply_step_rules([rule], [node('staticText', 'Monthly Active Users, 265,700', [16, 642, 370, 52])])
        self.assertEqual(a[0]['label'], 'Monthly Active Users, #')
        self.assertTrue(P.tree_pair(a, b)['ok'])
        self.assertEqual(ma, [{'x': 16, 'y': 642, 'w': 370, 'h': 52}])

    def test_unmasked_steps_untouched(self):
        self.assertEqual(P.step_rules([{'id': 'x', 'app': 'tapledger', 'step': '00-first'}], 'tapledger', '01-email'), [])

    def test_score_xct_masks_a_step_and_lists_it(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            # the animated row: Apple at x 234, Frostline at x 248 (mid-slide), and a bright card at different places
            side(t / 'mac/app', [node('staticText', 'Groceries', [234, 223, 53, 14]), node('staticText', 'Title', [99, 450, 204, 76])],
                 (100, 180, 200, 260))
            side(t / 'lin/app', [node('staticText', 'Groceries', [248, 223, 53, 14]), node('staticText', 'Title', [99, 450, 204, 76])],
                 (250, 180, 380, 260))
            rules = t / 'rules.json'
            for path, want in (('none', 'diverge'), (None, 'agree')):
                if path is None:
                    rules.write_text(json.dumps({'rules': [{'id': 'loop', 'app': 'app', 'step': '00-first', 'regions': [[0, 150, 402, 150]],
                                                            'reason': 'test'}]}))
                sm = P.score_xct(t / 'mac', t / 'lin', t / ('out-%s' % want), 'k', rules_path=path or str(rules))
                row = json.loads((t / ('out-%s' % want) / 'app.xct-parity.json').read_text())['steps'][0]
                self.assertEqual(row['result'], want, row)
            self.assertEqual(sm['masked_steps'][0]['rules'], ['loop'])
            self.assertEqual(sm['rules_sha256'], P.load_rules(str(rules))[1])
            self.assertIn('Steps compared outside masked parts', (t / 'out-agree' / 'SUMMARY.md').read_text())

    def test_invalid_mac_references_are_scoped_and_neutral_in_majority(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            (t / 'mac/app').mkdir(parents=True)
            (t / 'lin/app').mkdir(parents=True)
            for route, outcomes in (('mac', [True, False, True, True]), ('lin', [True, False, True, True])):
                rows = [{'step': name, 'ok': ok} for name, ok in zip(
                    ('00-first', '01-next', '02-valid', '03-valid'), outcomes)]
                (t / route / 'app/steps.jsonl').write_text('\n'.join(map(json.dumps, rows)))
            index = t / 'INDEX.test.json'
            index.write_text('original index')
            reason = 'pinned screenshot shows Home after Mac app crash'
            rules = t / 'rules.json'
            rules.write_text(json.dumps({'rules': [{
                'id': f'invalid-{step}', 'app': 'app', 'step': step, 'reason': reason,
                'no_valid_mac_reference': True, 'index_sha256': P.sha(index),
            } for step in ('00-first', '01-next')]}))
            locations = [t / 'r1', t / 'r2']
            for path in locations:
                sm = P.score_xct(t / 'mac', t / 'lin', path, 'kit', store=t, capture_set='test', rules_path=rules)
                self.assertEqual((sm['agree'], sm['compared'], sm['no_valid_mac_reference']), (2, 2, 2))
                self.assertEqual([row['reason'] for row in sm['no_valid_mac_reference_steps']], [reason, reason])
                self.assertIn('No valid Mac reference', (path / 'SUMMARY.md').read_text())
            sm, rows = P.majority(locations, t / 'maj', 'kit', store=t, capture_set='test')
            self.assertEqual((sm['agree'], sm['compared'], sm['no_valid_mac_reference'], sm['flaky_steps']), (2, 2, 2, 0))
            self.assertEqual(rows[0]['steps'][0]['reason'], reason)
            index.write_text('recaptured index')
            with self.assertRaisesRegex(SystemExit, 'same scored Mac index'):
                P.majority(locations, t / 'stale', 'kit', store=t, capture_set='test')
            sm = P.score_xct(t / 'mac', t / 'lin', t / 'recaptured', 'kit', store=t, capture_set='test', rules_path=rules)
            self.assertEqual((sm['agree'], sm['compared'], sm['no_valid_mac_reference']), (3, 3, 0))
            with self.assertRaisesRegex(SystemExit, 'mixed Mac reference validity'):
                P.majority([locations[0], t / 'recaptured'], t / 'mixed', 'kit', store=t, capture_set='test')

    def test_gate_refuses_mixed_rules(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            base = {'index_sha256': 'a' * 64, 'agree': {}, 'scale': 1}
            (t / 'base.json').write_text(json.dumps(base))
            for rs, ok in ((['x' * 64], True), (['x' * 64, 'y' * 64], False)):
                (t / 'm.json').write_text(json.dumps({'summary': {'store_index_sha256': 'a' * 64, 'runs': ['1', '2', '3'],
                                                                  'rules_sha256': rs}, 'apps': []}))
                v = P.gate(t / 'm.json', t / 'base.json')
                self.assertEqual(next(c['ok'] for c in v['checks'] if c['check'] == 'rules'), ok)

    def test_shipped_rules_file(self):
        rules, h = P.load_rules()
        self.assertTrue(h)
        ids = [r['id'] for r in rules]
        self.assertEqual(len(ids), len(set(ids)))
        for r in rules:
            self.assertTrue(r.get('reason'), r['id'])
            for x, y, w, h_ in list(r.get('regions') or []):   # a tree region may run past the screen (a scroll view's rows, a
                self.assertTrue(x < P.W1 and x + w > 0 and 0 <= y < P.H1, r['id'])   # sideways-scrolled card's parts)
            for x, y, w, h_ in list(r.get('image_regions', r.get('regions')) or []) if 'image_regions' in r else []:
                self.assertTrue(0 <= x and 0 <= y and x + w <= P.W1 and y + h_ <= P.H1, r['id'])


if __name__ == '__main__':
    unittest.main()
