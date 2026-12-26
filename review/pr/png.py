"""The little of PNG that a pull request's pictures need: read one, cut a part out, draw a frame around a place, put two beside each
other, write it. A picture is untrusted: a size that is too large or a file that ends early is refused. Stdlib only."""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

MAGIC = b'\x89PNG\r\n\x1a\n'
PIXELS_MAX = 20_000_000
Box = tuple[float, float, float, float]   # x, y, width, height


class Unreadable(ValueError):
    pass


@dataclass
class Picture:
    w: int
    h: int
    rows: list[bytearray]   # three bytes a pixel


def size(data: bytes) -> tuple[int, int]:
    """its width and height, or Unreadable when it is no PNG or larger than any phone's screen"""
    if len(data) < 45 or data[:8] != MAGIC or data[12:16] != b'IHDR':
        raise Unreadable('not a PNG')
    w, h = struct.unpack('>II', data[16:24])
    if not (0 < w <= 10_000 and 0 < h <= 10_000 and w * h <= PIXELS_MAX):
        raise Unreadable('a picture of %d by %d' % (w, h))
    return w, h


def _unfilter(raw: bytes, stride: int, h: int, step: int) -> list[bytearray]:
    rows: list[bytearray] = []
    above = bytearray(stride)
    for y in range(h):
        at = y * (stride + 1)
        kind, line = raw[at], bytearray(raw[at + 1:at + 1 + stride])
        if kind == 1:
            for i in range(step, stride):
                line[i] = (line[i] + line[i - step]) & 255
        elif kind == 2:
            line = bytearray((a + b) & 255 for a, b in zip(line, above, strict=True))
        elif kind == 3:
            for i in range(stride):
                line[i] = (line[i] + (((line[i - step] if i >= step else 0) + above[i]) >> 1)) & 255
        elif kind == 4:
            for i in range(stride):
                a, b, c = (line[i - step], above[i], above[i - step]) if i >= step else (0, above[i], 0)
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        elif kind:
            raise Unreadable('an unknown filter')
        rows.append(line)
        above = line
    return rows


def read(data: bytes) -> Picture:
    """8 bits a channel, not interlaced: what Frostline writes"""
    w, h = size(data)
    depth, colour, _, _, interlace = data[24:29]
    step = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(colour)
    if depth != 8 or interlace or step is None:
        raise Unreadable('an unknown kind of PNG')
    body, palette, at = [], b'', 8
    while at + 8 <= len(data):
        n, kind = int.from_bytes(data[at:at + 4], 'big'), data[at + 4:at + 8]
        if kind == b'IDAT':
            body.append(data[at + 8:at + 8 + n])
        elif kind == b'PLTE':
            palette = data[at + 8:at + 8 + n]
        elif kind == b'IEND':
            break
        at += 12 + n
    stride, room = w * step, (w * step + 1) * h
    try:
        raw = zlib.decompressobj().decompress(b''.join(body), room)
    except zlib.error as err:
        raise Unreadable('damaged') from err
    if len(raw) != room:
        raise Unreadable('it ends early')
    rows = _unfilter(raw, stride, h, step)
    if step == 3:
        return Picture(w, h, rows)
    out = []
    for line in rows:
        rgb = bytearray(w * 3)
        if colour == 3:
            if len(palette) < 3 * (max(line, default=0) + 1):
                raise Unreadable('its colours are missing')
            for k in range(3):
                rgb[k::3] = bytes(palette[v * 3 + k] for v in line)
        else:
            for k in range(3):
                rgb[k::3] = line[(k if colour == 6 else 0)::step]
        out.append(rgb)
    return Picture(w, h, out)


def apart(a: Picture, b: Picture, skip: int = 0) -> Box | None:
    """the smallest box with all that differs between two pictures of one size, below the first SKIP rows; None when nothing does"""
    if (a.w, a.h) != (b.w, b.h):
        return 0, 0, b.w, b.h
    rows = [y for y in range(skip, a.h) if a.rows[y] != b.rows[y]]
    left, right = a.w * 3, 0
    for y in rows:
        x = int.from_bytes(a.rows[y], 'big') ^ int.from_bytes(b.rows[y], 'big')
        left, right = min(left, a.w * 3 - (x.bit_length() + 7) // 8), max(right, a.w * 3 - ((x & -x).bit_length() - 1) // 8)
    return (left // 3, rows[0], (right + 2) // 3 - left // 3, rows[-1] + 1 - rows[0]) if rows else None


def write(p: Picture) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))
    raw = b''.join(b'\x00' + bytes(line) for line in p.rows)
    return MAGIC + chunk(b'IHDR', struct.pack('>IIBBBBB', p.w, p.h, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b'')


def cut(p: Picture, box: Box) -> Picture:
    """the part of it in this box, in its own pixels"""
    x0, y0 = max(0, min(p.w - 1, round(box[0]))), max(0, min(p.h - 1, round(box[1])))
    x1, y1 = max(x0 + 1, min(p.w, round(box[0] + box[2]))), max(y0 + 1, min(p.h, round(box[1] + box[3])))
    return Picture(x1 - x0, y1 - y0, [line[x0 * 3:x1 * 3] for line in p.rows[y0:y1]])


def frame(p: Picture, box: Box, colour: tuple[int, int, int], thick: int) -> None:
    """a line around the box, outside of it as far as the picture goes, so that it covers nothing of what it shows"""
    x0, y0 = round(box[0]) - thick, round(box[1]) - thick
    x1, y1 = round(box[0] + box[2]) + thick, round(box[1] + box[3]) + thick
    for y in range(max(0, y0), min(p.h, y1)):
        whole = y < y0 + thick or y >= y1 - thick
        for a, b in ([(x0, x1)] if whole else [(x0, x0 + thick), (x1 - thick, x1)]):
            a, b = max(0, a), min(p.w, b)
            if b > a:
                p.rows[y][a * 3:b * 3] = bytes(colour) * (b - a)


def beside(left: Picture, right: Picture, gap: int, ground: tuple[int, int, int]) -> Picture:
    h = max(left.h, right.h)

    def line(p: Picture, y: int) -> bytes:
        return bytes(p.rows[y]) if y < p.h else bytes(ground) * p.w
    return Picture(left.w + gap + right.w, h, [bytearray(line(left, y) + bytes(ground) * gap + line(right, y)) for y in range(h)])


def plain(w: int, h: int, colour: tuple[int, int, int]) -> Picture:
    return Picture(w, h, [bytearray(bytes(colour) * w) for _ in range(h)])
