"""Records Python's pick_scroller, scroll_state, scroll_plan and scroll_note over generated scrollers for scroll_oracle.json.
Run from canon/stack/tools: OUT=.../scroll_oracle.json python3 .../scroll_oracle_gen.py"""
import json, os, random, sys
sys.path.insert(0, '.')
os.environ.setdefault('FROSTLINE_HOME', os.path.abspath('..'))
os.environ.setdefault('FROSTLINE_STATE', '/tmp/gen-scroll-state')
sys.argv = ['frostline']
import frostline_core as F

random.seed(41)


def axis(name):
    lo = random.choice([0, 0, -20, 5.5])
    hi = random.choice([lo, lo + 0.5, lo + 300, lo + 4000.25, lo + 12000])
    pos = random.choice([lo, hi, (lo + hi) / 2, lo + 0.9, hi - 0.9, lo + 1.0])
    d = random.choice([(0, 1), (0, -1), (1, 0), (-1, 0)]) if name in ('x', 'y') else (0, 1)
    return {'a': name, 'pos': pos, 'min': lo, 'max': hi, 'd': list(d)}


def scroller(i):
    f = [random.choice([0, 16, 100]), random.choice([0, 100, 140]), random.choice([402, 300, 200, 0, 350.5]), random.choice([874, 600, 120, 0, 53.25])]
    sc = {'cls': random.choice(['UIScrollView', 'UICollectionView', 'SwiftUI.List']), 'f': f}
    if random.random() < .5:
        sc['id'] = random.choice(['main', 'rows', 3, None])
    names = random.sample(['y', 'x'], random.choice([1, 2]))
    sc['axes'] = [axis(n) for n in names]
    return sc


cases = []
for _ in range(400):
    scs = [scroller(i) for i in range(random.choice([0, 1, 2, 3, 5]))]
    later = random.random() < .5
    tree = {'scrollers': scs}
    sc, ax = F.pick_scroller(tree, later)
    item = {'scrollers': scs, 'later': later, 'pick': None if sc is None else [scs.index(sc), sc['axes'].index(ax)]}
    if sc is not None:
        item['plan'] = list(F.scroll_plan(sc, ax, later))
        ref = (sc.get('cls'), sc.get('id'), ax['a'], sc['f'])
        later_scs = json.loads(json.dumps(scs))
        for s2 in later_scs:
            for a2 in s2['axes']:
                a2['pos'] = a2['pos'] + random.choice([0, 30])
            if random.random() < .3:
                s2['f'] = [v + random.choice([0, 3]) for v in s2['f']]
        item['ref'] = [ref[0], ref[1], ref[2], ref[3]]
        item['later_scrollers'] = later_scs
        sc2, ax2 = F.scroll_state({'scrollers': later_scs}, ref)
        item['state'] = None if sc2 is None else [later_scs.index(sc2), sc2['axes'].index(ax2)]
    cases.append(item)
notes = []
for pages in (0, 1, 3):
    for stopped in ('none', 'limit', 'end', 'stuck', 'no-scroller', 'found', 'other'):
        for rng in (None, (0, 2000.5), (-20, 1234567.0)):
            rep = {'pages': pages, 'stopped': stopped, 'requested': 5}
            if rng:
                rep.update(container='X', axis='y', offset=1500.25 if rng[1] < 5000 else 7, range=list(rng))
            notes.append({'report': rep, 'want': F.scroll_note(rep)})
json.dump({'cases': cases, 'notes': notes}, open(os.environ['OUT'], 'w'))
