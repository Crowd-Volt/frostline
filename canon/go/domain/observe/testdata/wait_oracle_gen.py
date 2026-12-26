import json, random, sys, os, difflib
sys.path.insert(0, '.')
os.environ.setdefault('FROSTLINE_HOME', os.path.abspath('..'))
os.environ.setdefault('FROSTLINE_STATE', '/tmp/gen-oracle-state')
sys.argv = ['frostline']
import frostline_core as F
F.LOOP_HOLD_S = 1.0   # `wait --still` in Go holds one second (LoopHold), from the start of the watch; a waiting tap holds longer
random.seed(7)
words = ['General', 'Genera', 'Settings', 'Set', 'Sign in', 'Sign In', 'Done', 'Don', 'Continue to checkout', 'Wi-Fi', 'Wi‑Fi', 'Straße', 'Notifications', 'Privacy & Security', 'Battery', "Don't allow", 'Allow', 'OK', 'Cancel', 'café', 'x' * 220]
close = []
for _ in range(60):
    word = random.choice(words)
    poss = random.sample(words, random.randint(1, 8))
    cut = random.choice([0.74, 0.6])
    n = random.choice([1, 3])
    fw = F.fold_label(word)
    fp = [F.fold_label(p) for p in poss]
    close.append({'word': fw, 'poss': fp, 'n': n, 'cutoff': cut, 'want': difflib.get_close_matches(fw, fp, n=n, cutoff=cut)})
reprs = [{'s': s, 'want': repr(s)} for s in ['plain', "it's", 'say "hi"', "both ' and \"", 'tab\there', 'nl\n', 'back\\slash', 'café', 'emoji \U0001f600', '\x07bell', '​zw', '']]
closest = []
labels = ['General', 'Genera tion', 'Settings', 'Privacy', 'Wi-Fi', 'Done', 'Notifications', 'General settings']
for w in ['Genral', 'Wifi', 'Doen', 'Nothing', 'Notif']:
    closest.append({'label': w, 'labels': labels, 'want': F.closest_labels(w, labels)})
still = []
for case in range(8):
    cols, rows = F.TILE_COLS, F.TILE_ROWS
    nt = cols * rows
    loops = random.random() < .8
    watch = None if random.random() < .6 else set(random.sample(range(nt), 20))
    early = random.random() < .5
    quiet = random.choice([0.25, 0.5])
    size = (402, 874)
    w = F.ScreenWatch(None, quiet, loops, watch, F.LOOP_SHARE, early, F.STATUS_ROWS, size=size)
    w.first_move = 0.0
    cur = [1] * nt
    samples, want = [], []
    t = 0.0
    mode = random.choice(['still', 'spinner', 'move', 'loop'])
    for i in range(100):
        t = round(i / 15.0, 4)
        if mode == 'spinner':
            cur[random.choice([3, 4, 9])] = i % 5
        elif mode == 'move' and i < 60:
            cur = [random.randint(0, 3) for _ in range(nt)] if i % 3 == 0 else cur
        elif mode == 'loop':
            cur = [(i % 4) for _ in range(nt)] if i < 100 else cur
        samples.append([t, list(cur)])
        r = w.feed(t, list(cur))
        item = None
        if r is not None:
            item = {'still': bool(r['still']), 'animating': r.get('animating'), 'regional': bool(r.get('regional')), 'loop_ms': r.get('loop_ms') or 0,
                    'moving': (r.get('moving') or {}).get('tiles')}
        want.append({'verdict': item, 'changes': w.changes, 'changed': w.changed, 'moving': w.moving(), 'loop_ms': w.loop_ms() or 0})
    still.append({'quiet': quiet, 'loops': loops, 'watch': sorted(watch) if watch is not None else None, 'early': early, 'samples': samples, 'want': want})
json.dump({'close': close, 'repr': reprs, 'closest': closest, 'still': still}, open(sys.argv_out if hasattr(sys,'argv_out') else os.environ['OUT'], 'w'))
