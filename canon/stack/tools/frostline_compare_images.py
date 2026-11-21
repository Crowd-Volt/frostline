"""frostline_compare_images.py: the pictures `frostline compare` writes (PNG out of RGBA bytes; the reading side is
frostline_lookdiff.decode_png). Pure Python: a 402x874 still is 1.4 MB of RGBA, a few ms per pass over it."""
import struct
import zlib

GAP = 8
BG = (24, 24, 24, 255)
RED = (255, 40, 40, 255)


def write_png(w, h, rgba):
    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body) & 0xffffffff)
    rows = b''.join(b'\x00' + rgba[y * w * 4:(y + 1) * w * 4] for y in range(h))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(rows, 6)) + chunk(b'IEND', b'')


def diff_picture(old, new, w, h, boxes=()):
    """the old picture dimmed, every differing pixel red, the regions boxed in red"""
    out = bytearray(old)
    for y in range(h):
        a, b = y * w * 4, (y + 1) * w * 4
        ra, rb = old[a:b], new[a:b]
        if ra == rb:
            row = bytearray(ra)
            row[0::4] = bytes(v // 3 + 160 for v in ra[0::4])
            row[1::4] = bytes(v // 3 + 160 for v in ra[1::4])
            row[2::4] = bytes(v // 3 + 160 for v in ra[2::4])
            out[a:b] = row
            continue
        row = bytearray(ra)
        for x in range(w):
            i = x * 4
            if ra[i:i + 3] != rb[i:i + 3]:
                row[i:i + 4] = bytes(RED)
            else:
                row[i:i + 3] = bytes(v // 3 + 160 for v in ra[i:i + 3])
        out[a:b] = row
    for g in boxes:
        x0, y0, x1, y1 = g['x'], g['y'], min(w, g['x'] + g['w']) - 1, min(h, g['y'] + g['h']) - 1
        for x in range(x0, x1 + 1):
            for y in (y0, y1):
                out[(y * w + x) * 4:(y * w + x) * 4 + 4] = bytes(RED)
        for y in range(y0, y1 + 1):
            for x in (x0, x1):
                out[(y * w + x) * 4:(y * w + x) * 4 + 4] = bytes(RED)
    return bytes(out)


def side_by_side(panels, w, h):
    """(width, height, rgba) of equal-size panels left to right with a gap"""
    width = len(panels) * w + (len(panels) - 1) * GAP
    out = bytearray(bytes(BG) * (width * h))
    for k, p in enumerate(panels):
        ox = k * (w + GAP)
        for y in range(h):
            s = (y * width + ox) * 4
            out[s:s + w * 4] = p[y * w * 4:(y + 1) * w * 4]
    return width, h, bytes(out)


def shrink(rgba, w, h, factor):
    """every factor-th pixel each way (a contact sheet is for finding the step, not for reading it)"""
    nw, nh = w // factor, h // factor
    out = bytearray(nw * nh * 4)
    for y in range(nh):
        src = rgba[(y * factor * w) * 4:(y * factor * w + w) * 4]
        row = bytearray(nw * 4)
        for c in range(4):
            row[c::4] = src[c::4 * factor][:nw]
        out[y * nw * 4:(y + 1) * nw * 4] = row
    return nw, nh, bytes(out)


def contact_sheet(tiles, columns=5):
    """tiles: [(w, h, rgba)] of equal size, in a grid"""
    if not tiles:
        return None
    tw, th = tiles[0][0], tiles[0][1]
    cols = min(columns, len(tiles))
    rows = (len(tiles) + cols - 1) // cols
    width, height = cols * tw + (cols + 1) * GAP, rows * th + (rows + 1) * GAP
    out = bytearray(bytes(BG) * (width * height))
    for k, (w, h, px) in enumerate(tiles):
        ox, oy = GAP + (k % cols) * (tw + GAP), GAP + (k // cols) * (th + GAP)
        for y in range(h):
            s = ((oy + y) * width + ox) * 4
            out[s:s + w * 4] = px[y * w * 4:(y + 1) * w * 4]
    return write_png(width, height, bytes(out))
