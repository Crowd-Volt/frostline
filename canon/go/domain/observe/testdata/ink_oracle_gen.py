"""Records the Python node_ink / node_drawn over synthetic frames for ink_oracle.json.
Run from canon/stack/tools: OUT=.../ink_oracle.json python3 .../ink_oracle_gen.py"""
import base64, json, os, random, sys
sys.path.insert(0, '.')
os.environ.setdefault('FROSTLINE_HOME', os.path.abspath('..'))
os.environ.setdefault('FROSTLINE_STATE', '/tmp/gen-ink-state')
sys.argv = ['frostline']
import frostline_core as F

random.seed(5)
W, H = 90, 160
cases = []


def frame(kind):
    bg = random.choice([(255, 255, 255), (0, 0, 0), (28, 28, 30), (240, 240, 245)])
    px = [bg] * (W * H)
    if kind == 'blank':
        pass
    elif kind == 'text':
        for _ in range(3):
            x, y = random.randint(5, 60), random.randint(60, 140)
            for dy in range(random.randint(2, 6)):
                for dx in range(random.randint(8, 30)):
                    if y + dy < H and x + dx < W and random.random() < 0.6:
                        px[(y + dy) * W + x + dx] = (random.randint(0, 255),) * 3
    elif kind == 'noise':
        px = [tuple(random.randint(0, 255) for _ in range(3)) for _ in range(W * H)]
    elif kind == 'faint':
        for _ in range(4):
            px[random.randint(60, H - 1) * W + random.randint(0, W - 1)] = tuple(min(255, c + 30) for c in bg)
    elif kind == 'tie':
        for i in range(W * H):
            px[i] = (255, 255, 255) if (i // 7) % 2 else (0, 0, 0)
    raw = bytearray()
    for r, g, b in px:
        raw += bytes((r, g, b, 255))
    return bytes(raw)


frames = []
for kind in ['blank', 'text', 'text', 'noise', 'faint', 'tie']:
    raw = frame(kind)
    boxes = [[0, 0, 90, 160], [10, 70, 60, 30], [-5, 60, 30, 20], [80, 150, 30, 30], [20, 100, 1, 50], [20, 100, 50, 1.5], [10.4, 80.6, 33.3, 12.2],
             [0, 50, 90, 10], [30, 154, 20, 4], [5, 100, 0, 0], [200, 300, 10, 10]]
    want = []
    for box in boxes:
        ink = F.node_ink(raw, box, size=(W, H))
        want.append({'f': box, 'ink': None if ink is None else [ink[0], ink[1]], 'drawn': bool(F.node_drawn(raw, {'f': box}, size=(W, H)))})
    frames.append({'kind': kind, 'w': W, 'h': H, 'rgba': base64.b64encode(raw).decode(), 'want': want})
json.dump({'frames': frames}, open(os.environ['OUT'], 'w'))
