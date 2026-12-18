#!/usr/bin/env python3
"""A stand-in `frostline` for the link test: one device whose app scrolls, opens screens and takes typing, as fast as a real one,
and stamps into every picture when it was drawn and how many taps and keys it had taken by then. The page's canvas is read for
those stamps, so what is measured is what a person sees. The stamps are blocks of 30 points: the coarsest picture keeps them.

  live                     the stream (stdin: the page's input), as canon/go/service/verbs/input/live.go writes it
  device list|hold|release  one device, "phone"
  scene                    a recorded `frostline scene` (LINK_SCENE_RECS: a .recs file), played at its own pace, then still
"""
import io
import json
import os
import random
import sys
import threading
import time

W, H, CELL, BITS = 402, 874, 30, 12
TAP_MS = 60            # a tap's first changed picture, as measured on a lab (57-124 ms)


def stamp(draw, y, value):
    """value's low BITS bits as black and white blocks in a row"""
    for i in range(BITS):
        draw.rectangle([20 + i * CELL, y, 20 + (i + 1) * CELL - 1, y + CELL - 1], fill=(255,) * 3 if value >> i & 1 else (0,) * 3)


def article(seed):
    """a long page of text and pictures, about as hard to compress as an app's"""
    from PIL import Image, ImageDraw, ImageFont
    r = random.Random(seed)
    font = ImageFont.load_default(size=15)
    page = Image.new('RGB', (W, 4000), (255, 255, 255))
    d = ImageDraw.Draw(page)
    y = 60
    while y < 3900:
        if r.random() < 0.06:
            noise = Image.effect_noise((58, 32), 70).convert('RGB').resize((362, 200), Image.BICUBIC)
            tint = Image.new('RGB', (362, 200), tuple(r.randrange(40, 220) for _ in range(3)))
            page.paste(Image.blend(noise, tint, 0.5), (20, y))
            y += 214
            continue
        d.text((20, y), ' '.join(''.join(r.choice('abcdefghilmnoprstuvw') for _ in range(r.randrange(2, 10))) for _ in range(7)), (30, 30, 34), font)
        y += 22
    return page


def live():
    from PIL import Image, ImageDraw, ImageFont
    out, lock = sys.stdout.buffer, threading.Lock()
    font = ImageFont.load_default(size=17)

    def rec(head, body=b''):
        if body:
            head['bytes'] = len(body)
        with lock:
            out.write(json.dumps(head).encode() + b'\n' + body)
            out.flush()
    rec({'live': 1, 'w': W, 'h': H, 'device': 'phone', 'inputs': ['tap', 'swipe', 'touch', 'type', 'key']})
    pages = [article(i) for i in range(4)]
    state = {'taps': 0, 'text': '', 'keys': 0, 'page': 0, 'y': 0.0, 'from': 0.0, 'to': 0.0, 'began': 0.0, 'slide': 0.0}
    wake, went = threading.Condition(), []

    def inputs():
        n = 0
        for line in sys.stdin:
            n += 1
            e = json.loads(line)
            at = time.monotonic() + TAP_MS / 1000
            if e['kind'] == 'type':
                time.sleep(0.04 * len(e['text']))            # the injector's pace, a key at a time
            with wake:
                went.append((at, e))
                wake.notify()
            rec({'input': n, 'kind': e['kind'], 'ok': True, 'sent_ms': 1.0})
        with wake:
            went.append((0, None))
            wake.notify()
    threading.Thread(target=inputs, daemon=True).start()
    seq, dirty, forever = 0, True, os.environ.get('LINK_SCROLL') == '1'
    while True:
        now = time.monotonic()
        with wake:
            while went and went[0][0] <= now:
                _, e = went.pop(0)
                if e is None:
                    return
                dirty = True
                if e['kind'] == 'tap':
                    state.update(taps=state['taps'] + 1, page=(state['page'] + 1) % 4, y=0.0, to=0.0, slide=now)
                elif e['kind'] == 'swipe':
                    state.update({'from': state['y'], 'to': max(0.0, min(3000.0, state['y'] - (e['y2'] - e['y1']) * 2)), 'began': now})
                elif e['kind'] == 'type':
                    state.update(text=(state['text'] + e['text'])[-28:], keys=state['keys'] + len(e['text']))
        if forever:
            state['y'], dirty = (state['y'] + 8) % 3000, True
        else:
            t = min(1.0, (now - state['began']) / 0.8)
            y = state['from'] + (state['to'] - state['from']) * (1 - (1 - t) ** 3) if state['to'] != state['y'] else state['y']
            dirty, state['y'] = dirty or y != state['y'], state['to'] if t >= 1 else y
        slide = min(1.0, (now - state['slide']) / 0.35)                # a screen opens over 0.35 s
        dirty = dirty or slide < 1
        if dirty:
            page = pages[state['page']].crop((0, int(state['y']), W, int(state['y']) + H))
            if slide < 1:
                under = pages[(state['page'] - 1) % 4].crop((0, 0, W, H))
                under.paste(page, (int(W * (1 - slide) ** 3), 0))
                page = under
            d = ImageDraw.Draw(page)
            d.rectangle([0, 0, W, 132], fill=(246, 246, 248))
            d.text((20, 104), state['text'], (0, 0, 0), font)
            at = int(time.time() * 1000)
            stamp(d, 8, at >> BITS)
            stamp(d, 38, at)
            stamp(d, 68, state['taps'] << 6 | state['keys'])
            buf = io.BytesIO()
            page.save(buf, 'JPEG', quality=70)
            seq += 1
            rec({'frame': seq, 'presented_unix_ms': time.time() * 1000, 'w': W, 'h': H, 'type': 'image/jpeg'}, buf.getvalue())
            dirty = slide < 1
        with wake:
            wake.wait(max(0.0, 1 / 60 - (time.monotonic() - now)) if dirty or forever or state['to'] != state['y'] else
                      max(0.001, went[0][0] - time.monotonic()) if went else 5)


def scene():
    """the records of a recording, each after its meta line {"t", "src", "n", "b"}: n bytes of line, b of body"""
    out = sys.stdout.buffer
    with open(os.environ['LINK_SCENE_RECS'], 'rb') as f:
        began = first = None
        while meta := f.readline():
            m = json.loads(meta)
            line, body = f.read(m['n']), f.read(m['b'])
            if m.get('src') != 'scene':
                continue
            first = m['t'] if first is None else first
            began = time.monotonic() if began is None else began
            time.sleep(max(0.0, (m['t'] - first) - (time.monotonic() - began)))
            out.write(line + body)
            out.flush()
    while True:
        time.sleep(3600)


def main():
    args = sys.argv[1:]
    if args[:1] == ['--device']:
        args = args[2:]
    if args == ['live']:
        live()
    elif args == ['scene'] and os.environ.get('LINK_SCENE_RECS'):
        scene()
    elif args == ['device', 'list']:
        print(json.dumps({'ok': True, 'devices': [{'device': 'phone', 'session': 's1', 'app': 'Link.app', 'state': 'ready',
                                                   'internal': False, 'device_type': {'name': 'iPhone 17', 'points': [W, H]}}]}))
    elif args == ['app', 'list']:
        print(json.dumps({'ok': True, 'apps': []}))
    else:
        print(json.dumps({'ok': True, 'answered': False}))


if __name__ == '__main__':
    main()
