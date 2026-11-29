"""Records the Python multitouch planners' plans for the Go planners' tests (python_multitouch.json).

Run with the tools folder of the kit the plans come from:
    python3 record_multitouch.py canon/stack/tools > python_multitouch.json
Recorded once at main b59f625b2, before `multitouch` moved to Go. A digest is the step count, a hash of every step's kind, delay,
arg and reserved, the positions of about 24 steps and the sums of all positions.
"""

import hashlib
import json
import os
import random
import struct
import sys
import tempfile
from pathlib import Path

TOOLS = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(TOOLS))
os.environ['FROSTLINE_HOME'] = str(TOOLS.parents[1])
os.environ['FROSTLINE_STATE'] = tempfile.mkdtemp(prefix='fl-mt-oracle-')
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as core  # noqa: E402


def digest(plan):
    rows, sx, sy = [], 0.0, 0.0
    h = hashlib.sha256()
    for p in plan:
        kind, delay, x, y, arg, res = struct.unpack('<IIddII', p)
        h.update(struct.pack('<IIII', kind, delay, arg, res))
        sx, sy = sx + x, sy + y
        rows.append((x, y))
    n = len(plan)
    pick = sorted(set(round(i * (n - 1) / 23) for i in range(24))) if n else []
    return {'shape': h.hexdigest(), 'at': [[i, rows[i][0], rows[i][1]] for i in pick], 'sum': [sx, sy], 'n': n}


def finger(rng, t0, t1, samples):
    ts = sorted(rng.uniform(t0, t1) for _ in range(samples - 2))
    x, y = rng.uniform(-20, 420), rng.uniform(-20, 900)
    out = [[t0, x, y]]
    for t in ts:
        x, y = x + rng.uniform(-60, 60), y + rng.uniform(-60, 60)
        out.append([t, x, y])
    out.append([t1, x + rng.uniform(-60, 60), y + rng.uniform(-60, 60)])
    return out


rng = random.Random(1129)
cases = []
fixed = [
    # pinch out, two fingers on a line
    [[[0, 150, 400], [30, 150, 400], [330, 100, 400], [360, 100, 400]], [[0, 250, 400], [30, 250, 400], [330, 300, 400], [360, 300, 400]]],
    # one finger held in place for 20 s
    [[[0, 200, 400], [20000, 200, 400]]],
    # a finger held 600 ms, then dragged
    [[[0, 200, 400], [600, 200, 400], [900, 200, 200]]],
    # fingers that start and lift at different times
    [[[0, 100, 100], [500, 300, 300]], [[200, 300, 100], [700, 100, 300]], [[350, 200, 500], [400, 200, 500]]],
    # agent-device's swipe: down, move at 100 ms, lift at 100 + hold
    [[[0, 200, 700], [100, 200, 700], [300, 200, 300]]],
    # a three-sample path that is not that shape (two fingers)
    [[[0, 100, 100], [100, 100, 100], [300, 200, 200]], [[0, 300, 100], [150, 300, 100], [300, 200, 200]]],
    # five fingers
    [[[0, 40 + 80 * i, 300], [250, 40 + 80 * i, 500]] for i in range(5)],
    # too long to fit at 16 ms
    [[[0, 100, 100], [200000, 300, 700]]],
    # a lift and a down at the same time
    [[[0, 100, 100], [100, 200, 200]], [[100, 300, 300], [200, 100, 100]]],
    # off the screen on every side
    [[[0, -30, -30], [200, 500, 1000]]],
]
for paths in fixed:
    cases.append({'paths': paths})
for _ in range(40):
    count = rng.randint(1, 5)
    t0 = rng.choice([0, 0, 10, 100])
    paths = []
    for _ in range(count):
        start = t0 + rng.choice([0, 0, 30, 90])
        paths.append(finger(rng, start, start + rng.choice([60, 200, 500, 1500]), rng.randint(2, 6)))
    cases.append({'paths': paths})
for frame in (None, 4, 16, 33, 8):
    for c in cases[:12]:
        c.setdefault('frame_ms', [])
        c['frame_ms'].append(frame or 16)

out = {'fit': [], 'xctest': [], 'errors': []}
size = (402, 874)
for c in cases:
    for frame in c.get('frame_ms', [16]):
        paths = [[tuple(s) for s in f] for f in c['paths']]
        try:
            plan, used = core.plan_multitouch_fit(paths, frame, size=size)
            out['fit'].append({'paths': c['paths'], 'frame_ms': frame, 'used': used, 'ok': digest(plan)})
        except core.Fail as e:
            out['fit'].append({'paths': c['paths'], 'frame_ms': frame, 'error': str(e)})
    try:
        plan = core.plan_xctest_paths([[tuple(s) for s in f] for f in c['paths']], size=size)
        out['xctest'].append({'paths': c['paths'], 'ok': digest(plan)})
    except core.Fail as e:
        out['xctest'].append({'paths': c['paths'], 'error': str(e)})
for bad in ([], [[[0, 1, 1]]], [[[5, 1, 1], [0, 2, 2]]], [[[0, 1, 1], [1, 2, 2]]] * 6):
    for name, fn in (('fit', lambda p: core.plan_multitouch_fit(p, 16, size=size)), ('xctest', lambda p: core.plan_xctest_paths(p, size=size))):
        try:
            fn([[tuple(s) for s in f] for f in bad])
            out['errors'].append({'paths': bad, 'planner': name, 'error': ''})
        except core.Fail as e:
            out['errors'].append({'paths': bad, 'planner': name, 'error': str(e)})
json.dump(out, sys.stdout)
