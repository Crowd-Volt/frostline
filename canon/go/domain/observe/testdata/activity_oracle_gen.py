"""Records the Python ActivityWatch (frostline_demand.py) over scripted activity records for activity_oracle.json.
Run from canon/stack/tools: OUT=.../activity_oracle.json python3 .../activity_oracle_gen.py"""
import json, os, random, sys
sys.path.insert(0, '.')
import frostline_demand as D

random.seed(11)
SIZE = (402, 874)
cases = []


def record(steps):
    """steps: [(now, record)], record = None | (count, (x, y, w, h)); returns the case with the watch's state after each step"""
    it = iter([s[1] for s in steps])
    cur = {}

    def read():
        r = next(it)
        return None if r is None else {'count': r[0], 'box': r[1], 'ns': 0, 'served': 0, 'rasterized': 0, 'demand': True}

    w = D.ActivityWatch(read, size=SIZE, status_rows=100)
    out = []
    for now, _ in steps:
        w.feed(now)
        out.append({'changes': w.changes, 'changed': w.changed, 'loops': w.loops})
    return {'steps': [[n, None if r is None else [r[0], list(r[1])]] for n, r in steps], 'want': out}


def script(kind, n=60):
    steps, count, t = [], 100, 0.0
    for i in range(n):
        t = round(i * random.choice([0.05, 0.1, 0.3]) + t, 4) if i else 0.0
        if kind == 'caret':
            if i % 3 == 0:
                count += 1
            box = (200 + random.choice([0, 0, 1]), 400, 2, 18 + random.choice([0, 0, 1]))
        elif kind == 'caret-then-type':
            if i % 2 == 0:
                count += 1
            box = (200, 400, 2, 18) if i < 30 else (random.choice([200, 210, 220]), 400, 12, 18)
        elif kind == 'spinner':
            count += random.choice([0, 1, 1])
            box = (180, 420, 40, 40)
        elif kind == 'spinner-moving':
            count += 1
            box = (180 + i, 420, 40, 40)
        elif kind == 'status':
            count += random.choice([0, 1])
            box = (300, 10, 90, 30)
        elif kind == 'content':
            count += random.choice([0, 0, 1])
            box = (random.randint(0, 300), random.randint(100, 800), random.randint(1, 100), random.randint(1, 100))
        elif kind == 'restart':
            count = count + 1 if i < 25 else (5 + i if i > 25 else 5)
            box = (100, 300, 80, 80)
        elif kind == 'missing':
            count += random.choice([0, 1])
            box = (100, 300, 80, 80)
            if i % 7 == 3:
                steps.append((t, None))
                continue
        elif kind == 'nobox':
            count += random.choice([0, 1])
            box = (0, 0, 0, 0)
        elif kind == 'jump':
            count += random.choice([0, 3, 40])
            box = (50, 500, 120, 60)
        elif kind == 'mixed':
            count += random.choice([0, 1, 1])
            box = random.choice([(180, 420, 40, 40), (200, 400, 2, 18), (10, 300, 380, 200), (300, 10, 90, 30), (180, 420, 36, 44)])
        steps.append((t, (count, box)))
    return steps


for kind in ['caret', 'caret-then-type', 'spinner', 'spinner-moving', 'status', 'content', 'restart', 'missing', 'nobox', 'jump', 'mixed']:
    for _ in range(4):
        cases.append(dict(kind=kind, **record(script(kind, random.choice([20, 60, 120])))))
# a spinner that starts after content changed: the earlier rounds in its box are taken back once it is proven
steps = [(0.0, (1, (10, 200, 20, 20))), (0.5, (2, (180, 420, 40, 40))), (0.9, (3, (180, 420, 40, 40))), (1.1, (4, (180, 420, 40, 40))),
         (1.7, (5, (180, 420, 40, 40))), (2.0, (6, (180, 420, 40, 40)))]
cases.append(dict(kind='proof-takes-back', **record(steps)))
json.dump({'size': list(SIZE), 'cases': cases}, open(os.environ['OUT'], 'w'))
