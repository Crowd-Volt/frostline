"""frostline_mcpimg.py: the pictures an MCP result carries inline, and what happens when one is too big (round 27, DJ project ask 7).

A tool result may hold image blocks: the contact sheet of a take, a screenshot, a failed expectation's screen, a recording's strip. Until
now each was read with its own cap and one that was over it was silently left out. One policy for all of them:

  * a PNG up to CAP bytes (default 1 MiB, FROSTLINE_MCP_IMAGE_CAP) goes inline as it is;
  * a bigger one is shrunk by a whole factor (2, 3, 4, 6, 8: nearest pixel, so text stays crisp) until it fits, and the note says from
    what size to what size;
  * one that cannot fit, or cannot be read, is not inlined: the note says why and names the file on the box (the path fallback);
  * a clip is a small animated PNG (APNG: up to 24 frames spread over the take, at most 240 px wide, up to CLIP_CAP bytes, default 1 MiB,
    FROSTLINE_MCP_CLIP_CAP), shown as the first frame where a client cannot animate; a video file over VIDEO_CAP (2 MiB) is not embedded:
    its path is returned.

Pure Python, standard library only (zlib and struct): the kit has no image library and may have no ffmpeg.
"""
import json
import os
import struct
import zlib

import frostline_lookdiff as LD
import frostline_record as REC

SHRINKS = (1, 2, 3, 4, 6, 8)
CLIP_FRAMES = 24
CLIP_WIDTH = 240
CLIP_MIN_DELAY_MS, CLIP_MAX_DELAY_MS = 40, 1000


def _cap(name, default):
    try:
        return max(1 << 14, int(os.environ.get(name) or default))
    except ValueError:
        return default


def image_cap():
    return _cap('FROSTLINE_MCP_IMAGE_CAP', 1 << 20)


def clip_cap():
    return _cap('FROSTLINE_MCP_CLIP_CAP', 1 << 20)


def video_cap():
    return _cap('FROSTLINE_MCP_VIDEO_CAP', 2 << 20)


def _decode(data):
    try:
        return LD.decode_png(data)
    except (ValueError, LD.PngTooBig):
        return None


def shrink(w, h, rgba, f):
    """nearest-pixel reduction by the whole factor f: (w2, h2, rgba2)"""
    if f == 1:
        return w, h, rgba
    w2, h2 = max(1, w // f), max(1, h // f)
    out = bytearray()
    row = w * 4
    for y in range(h2):
        line = rgba[y * f * row:y * f * row + row]
        out += b''.join(line[x * f * 4:x * f * 4 + 4] for x in range(w2))
    return w2, h2, bytes(out)


def fit_png(data, cap=None):
    """(png bytes or None, note). The note: {'inline': True, 'bytes': N} (+ 'scaled_from'/'scaled_to' when shrunk) or
    {'inline': False, 'why': ..., 'bytes': N}"""
    cap = cap or image_cap()
    n = len(data)
    if not data or data[:4] != b'\x89PNG':
        return None, {'inline': False, 'why': 'not a PNG', 'bytes': n}
    if n <= cap:
        return data, {'inline': True, 'bytes': n}
    pic = _decode(data)
    if pic is None:
        return None, {'inline': False, 'why': 'a PNG of %d bytes over the %d byte cap that cannot be shrunk here (not 8-bit RGB or RGBA, or over 4.5 million pixels)'
                      % (n, cap), 'bytes': n}
    w, h, rgba = pic
    for f in SHRINKS[1:]:
        w2, h2, small = shrink(w, h, rgba, f)
        out = REC.png(small, w2, h2, 6)
        if len(out) <= cap:
            return out, {'inline': True, 'bytes': len(out), 'scaled_from': [w, h], 'scaled_to': [w2, h2], 'original_bytes': n}
    return None, {'inline': False, 'why': 'the picture is %d bytes (%d x %d) and still over the %d byte cap at 1/%d' % (n, w, h, cap, SHRINKS[-1]),
                  'bytes': n}


def image_block(png):
    import base64
    return {'type': 'image', 'data': base64.b64encode(png).decode(), 'mimeType': 'image/png'}


def with_note(blocks, notes):
    """the text block that says what became of the pictures that were not inlined or were shrunk (nothing when all went as they were)"""
    odd = [n for n in notes if n and (not n.get('inline') or n.get('scaled_to'))]
    if not odd:
        return blocks
    return blocks + [{'type': 'text', 'text': json.dumps({'images': odd}, separators=(',', ':'))}]


# ---------------------------------------------------------------------------------------------------------------------------- clips

def _chunk(tag, body):
    return struct.pack('>I', len(body)) + tag + body + struct.pack('>I', zlib.crc32(tag + body) & 0xffffffff)


def apng(frames, delays_ms, cap=None, width=CLIP_WIDTH):
    """(animated PNG bytes or None, note) from decoded frames [(w, h, rgba)] and each frame's time on screen in ms. Frames are dropped
    (every other one) and the picture narrowed until it fits CAP; the first frame is also the still a client without animation shows."""
    cap = cap or clip_cap()
    if not frames:
        return None, {'inline': False, 'why': 'no frames', 'bytes': 0}
    frames, delays = list(frames), list(delays_ms)
    w0, h0 = frames[0][0], frames[0][1]
    f = max(1, -(-w0 // width))
    attempts = 0
    while True:
        attempts += 1
        small = [shrink(w, h, rgba, f) for (w, h, rgba) in frames]
        w, h = small[0][0], small[0][1]
        small = [s for s in small if (s[0], s[1]) == (w, h)]   # a frame of another size (a rotation) cannot join the clip
        d = delays[:len(small)]
        out = bytearray(b'\x89PNG\r\n\x1a\n')
        out += _chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
        out += _chunk(b'acTL', struct.pack('>II', len(small), 0))
        seq = 0
        for i, (fw, fh, rgba) in enumerate(small):
            rgb = bytearray(fw * fh * 3)
            rgb[0::3], rgb[1::3], rgb[2::3] = rgba[0::4], rgba[1::4], rgba[2::4]
            raw = b''.join(b'\x00' + bytes(rgb[y * fw * 3:(y + 1) * fw * 3]) for y in range(fh))
            comp = zlib.compress(raw, 6)
            out += _chunk(b'fcTL', struct.pack('>IIIIIHHBB', seq, fw, fh, 0, 0, int(max(1, d[i])), 1000, 0, 0))
            seq += 1
            if i == 0:
                out += _chunk(b'IDAT', comp)
            else:
                out += _chunk(b'fdAT', struct.pack('>I', seq) + comp)
                seq += 1
        out += _chunk(b'IEND', b'')
        if len(out) <= cap:
            return bytes(out), {'inline': True, 'bytes': len(out), 'frames': len(small), 'size': [w, h], 'animated': len(small) > 1}
        if len(frames) > 4 and attempts % 2:   # first fewer frames (the time stays: each kept frame shows for the dropped one's time too)
            kept = list(range(0, len(frames), 2))
            delays = [sum(delays[i:i + 2]) for i in kept]
            frames = [frames[i] for i in kept]
        elif w > 80:
            f += 1
        else:
            return None, {'inline': False, 'why': 'a clip of %d frames is still over the %d byte cap at %d px wide' % (len(small), cap, w), 'bytes': len(out)}


def pick_frames(rows, limit=CLIP_FRAMES):
    """of a take's frames.json rows [{'i', 't_ms'}], at most `limit` spread evenly over its time: [(index, delay_ms)]"""
    # a recording's frames.json rows number their frame `i` (frames/NNNNNN.png); `index` is accepted too
    rows = [dict(r, index=r.get('i', r.get('index'))) for r in rows if isinstance(r, dict) and isinstance(r.get('t_ms'), (int, float))
            and isinstance(r.get('i', r.get('index')), int)]
    if not rows:
        return []
    rows.sort(key=lambda r: r['t_ms'])
    if len(rows) > limit:
        step = (len(rows) - 1) / float(limit - 1)
        rows = [rows[round(i * step)] for i in range(limit)]
    out = []
    for i, r in enumerate(rows):
        nxt = rows[i + 1]['t_ms'] if i + 1 < len(rows) else r['t_ms'] + 500
        out.append((r['index'], int(min(CLIP_MAX_DELAY_MS, max(CLIP_MIN_DELAY_MS, nxt - r['t_ms'])))))
    return out


def clip_from_take(read, directory, cap=None):
    """(APNG bytes or None, note) from a recording directory: frames.json and frames/NNNNNN.png. `read(path, limit)` returns bytes or
    None, so it is read the way the server reads any output (as the caller, for a member)."""
    try:
        meta = json.loads((read(os.path.join(directory, 'frames.json'), 8 << 20) or b'{}').decode())
    except ValueError:
        meta = {}
    picks = pick_frames(meta.get('frames') or [])
    if len(picks) < 2:
        return None, {'inline': False, 'why': 'a clip needs at least two kept frames', 'bytes': 0}
    frames, delays = [], []
    for index, delay in picks:
        data = read(os.path.join(directory, 'frames', '%06d.png' % index), 6 << 20)
        pic = _decode(data) if data else None
        if pic:
            frames.append(pic)
            delays.append(delay)
    if len(frames) < 2:
        return None, {'inline': False, 'why': 'the frames are not PNG files this server can read (a raw take keeps frames.raw)', 'bytes': 0}
    return apng(frames, delays, cap)
