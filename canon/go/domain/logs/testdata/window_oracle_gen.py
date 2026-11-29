"""NOTE: the Python functions this records were deleted when the Go core took `logs`; run it from a checkout of 974104aa0 (the parent) to record again.
Records Python's read_log_window and read_log_tail over generated files for window_oracle.json.
Run from canon/stack/tools: OUT=.../window_oracle.json python3 .../window_oracle_gen.py"""
import base64, json, os, random, sys, tempfile
sys.path.insert(0, '.')
os.environ.setdefault('FROSTLINE_HOME', os.path.abspath('..'))
os.environ.setdefault('FROSTLINE_STATE', '/tmp/gen-window-state')
sys.argv = ['frostline']
import frostline_core as F

random.seed(53)
PIECES = ['alpha', 'beta line', 'gamma', 'é日本', ' ', '\r', '\x0b', 'tab\there', '', 'a' * 70, 'x', 'bad\xff'.encode('latin-1').decode('latin-1')]


def content():
    n = random.randint(0, 40)
    out = b''
    for _ in range(n):
        piece = random.choice(PIECES).encode('utf-8', 'surrogatepass') if random.random() < .9 else bytes(random.choice([0xff, 0xc3, 0xe2, 0x82]) for _ in range(2))
        out += piece + random.choice([b'\n', b'\n', b'\n', b'\r\n', b' ', b''])
    if random.random() < .5:
        out = out.rstrip(b'\n')
    return out


cases = []
F.LOG_WINDOW = 200
with tempfile.TemporaryDirectory() as d:
    for i in range(400):
        data = content()
        path = os.path.join(d, 'f%d' % i)
        open(path, 'wb').write(data)
        size = len(data)
        kind = random.choice(['window', 'window-cursor', 'tail', 'tail', 'tail-keep'])
        item = {'data': base64.b64encode(data).decode(), 'kind': kind}
        if kind == 'window':
            lines, start, end = F.read_log_window(path, size, None)
            item.update(want={'lines': lines, 'start': start, 'end': end})
        elif kind == 'window-cursor':
            cursor = random.randint(0, size) if size else 0
            lines, start, end = F.read_log_window(path, size, cursor)
            item.update(cursor=cursor, want={'lines': lines, 'start': start, 'end': end})
        else:
            want = random.choice([1, 2, 5, 40])
            block = random.choice([7, 16, 64, 1 << 20])
            cap = random.choice([None, 30, 100])
            sub = random.choice(['a', 'e', 'x']) if kind == 'tail-keep' else None
            keep = (lambda l, sub=sub: sub in l) if sub else None
            lines, start, end, cut = F.read_log_tail(path, size, want, keep, block=block, cap=cap)
            item.update(want_lines=want, block=block, cap=cap, sub=sub, want={'lines': lines, 'start': start, 'end': end, 'cut': bool(cut)})
        cases.append(item)
json.dump({'cases': cases}, open(os.environ['OUT'], 'w'))
