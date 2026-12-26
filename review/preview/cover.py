#!/usr/bin/env python3
"""Which rows of a screen lie under an opaque layer. An open sheet leaves the screen below it in the accessibility tree.

The tree does not say so: a row has a place, but no order from front to back and nothing about see-through. A place alone
proves nothing. The run's own pictures do. An earlier screen of the same run is *under* this one when this tree still holds its
rows, each at its place. What it drew then says what the layer over it does:

  covered   nothing it drew is left in this picture, and the picture is plain where it is quiet
  shows     pieces of it are in this picture, as they were, dimmed or inverted: a see-through layer, a half-open sheet, no layer
  None      not known: frosted glass, too little drawn to judge, or no lossless picture

Only a screen that is covered on one side and known on the other sets rows aside. All else is compared whole, as if this
module were not there. A row set aside is one of the earlier screen's own rows, so that screen's own diff has it. Stdlib only.

MEASURED 2026-12-22 on 24 runs of a real app (48 sheets over a held screen, 3x pictures), in cells that the lower screen had
drawn in: an opaque sheet left 0 to 2 of 357 to 1418 cells matching (two avatars at one place); the same sheet at 2% see-through
58 or more; one whose top edge left 20 pt of the lower screen 8 or more. Where it is quiet, a real sheet is plain in 94% of the
cells or more, and frosted glass (10% or more of a picture blurred by 12 pt) in 75% or fewer.
"""
from __future__ import annotations

import functools
import struct
import zlib
from collections import Counter
from operator import mul
from pathlib import Path

import states as S

TREE_ROWS_MAX = 200      # look lists no more rows than this: a full tree says nothing about what lies below its last row
HELD_MIN = 0.95          # the share of the earlier screen's rows this tree must hold, each with its text and place
CELL_W, CELL_H = 16, 4   # points: about two letters of small text, so a thin strip of the lower screen has cells of its own
INK = 6                  # the standard deviation (of 255) from which a cell has something drawn in it
FAINT = 2                # and from which it can be a trace of the lower screen, not rounding
PLAIN = 0.5              # below it a cell is one colour
SAME = 0.9               # the correlation, of either sign, from which two cells show one drawing
INK_MIN = 40             # fewer drawn cells than this are too few to judge a screen by
QUIET_MIN = 20           # the same for the cells where this picture draws nothing
STRAY_MAX = 3            # cells that match by chance
SHOWS_MIN = 8            # cells that match because the lower screen is there
PLAIN_MIN = 0.9          # the share of the quiet cells that are plain under an opaque layer
PIXELS_MAX = 40_000_000


@functools.lru_cache(maxsize=32)
def picture(png: Path | None, width: float | None) -> list[bytes] | None:
    """The picture as one green byte per point, row by row. None unless it is an 8-bit PNG with unfiltered rows at a whole
    scale, which is what the kit writes: a JPEG's own noise would hide a faint trace."""
    if png is None or not width:
        return None
    try:
        data = png.read_bytes()
        w, h, depth, colour, _, _, interlace = struct.unpack('>IIBBBBB', data[16:29])
        channels, scale = {2: 3, 6: 4}.get(colour, 0), round(w / width)
        if (data[:8] != b'\x89PNG\r\n\x1a\n' or depth != 8 or not channels or interlace or scale < 1 or scale * width != w
                or w * h > PIXELS_MAX):
            return None
        idat, at = [], 8
        while at + 8 <= len(data):
            n = int.from_bytes(data[at:at + 4], 'big')
            if data[at + 4:at + 8] == b'IDAT':
                idat.append(data[at + 8:at + 8 + n])
            at += 12 + n
        stride = 1 + w * channels
        raw = zlib.decompressobj().decompress(b''.join(idat), h * stride)
    except (OSError, struct.error, zlib.error, OverflowError):
        return None
    out = []
    for y in range(h // scale):
        line = raw[(y * scale + scale // 2) * stride:][:stride]
        if len(line) != stride or line[0] != 0:
            return None
        out.append(line[1 + scale // 2 * channels + 1::scale * channels])
    return out


def _spread(cell: bytes) -> int:
    """n² times the variance"""
    return len(cell) * sum(v * v for v in cell) - sum(cell) ** 2


def look(under: list[bytes] | None, top: list[bytes] | None, bar: float = S.STATUS_BAR_PT) -> str | None:
    """'covered', 'shows' or None: what the picture `top` has of the picture `under` below the status bar (the module's head has the words)"""
    if not under or not top:
        return None
    n = CELL_W * CELL_H
    ink, faint, plain = ((level * n) ** 2 for level in (INK, FAINT, PLAIN))
    drawn = same = quiet = blank = 0
    for y in range(int(bar) + 1, min(len(under), len(top)) - CELL_H + 1, CELL_H):
        for x in range(0, min(len(under[y]), len(top[y])) - CELL_W + 1, CELL_W):
            a = b''.join(line[x:x + CELL_W] for line in under[y:y + CELL_H])
            if max(a) - min(a) < INK or (va := _spread(a)) < ink:
                continue
            drawn += 1
            b = b''.join(line[x:x + CELL_W] for line in top[y:y + CELL_H])
            vb = _spread(b)
            if vb >= faint:
                same += (n * sum(map(mul, a, b)) - sum(a) * sum(b)) ** 2 >= SAME ** 2 * va * vb
            if vb < ink:
                quiet += 1
                blank += vb < plain
    if drawn < INK_MIN:
        return None
    if same >= SHOWS_MIN:
        return 'shows'
    return 'covered' if same <= STRAY_MAX and quiet >= QUIET_MIN and blank >= PLAIN_MIN * quiet else None


def held(under: S.State, top: S.State) -> set[int] | None:
    """the places in `top.rows` of the earlier screen's rows, or None when this tree does not hold that screen"""
    theirs = [(r, line) for r, line in zip(under.rows, under.lines, strict=True) if r['role'] != 'keyboard']
    want = Counter(line for _, line in theirs)
    asked = want
    if len(top.raw_rows) >= TREE_ROWS_MAX:   # cut at its end: ask only for the rows it had room for
        reach = max((r['at'][1] for r in top.rows if r.get('at')), default=0) - 2 * S.GRID_PT
        asked = Counter(line for r, line in theirs if not r.get('at') or r['at'][1] <= reach)
    if not asked or (asked & Counter(top.lines)).total() < HELD_MIN * asked.total():
        return None
    out = set()
    for i, line in enumerate(top.lines):
        if want[line] > 0:
            want[line] -= 1
            out.add(i)
    return out


def under(base: S.State, head: S.State, pairs: list[tuple[S.State, S.State]]) -> tuple[S.State, S.State, list[dict]]:
    """The pair without the rows that lie covered under it, and one record per screen under it that made a difference:
    {'screen', 'base', 'head': 'covered' or 'shows', 'rows': {'base', 'head'}}. A screen covered on one side only takes its
    rows from that side only, so the other side's rows show up as what they are: now in sight, or no longer."""
    drop: tuple[set[int], set[int]] = (set(), set())
    found = []
    for ub, uh in pairs:
        if ub.order >= base.order or uh.order >= head.order:
            continue
        rows = held(ub, base), held(uh, head)
        if None in rows:
            continue
        how = tuple(look(picture(u.shot, u.width), picture(t.shot, t.width), t.bar) for u, t in ((ub, base), (uh, head)))
        if None in how or 'covered' not in how:
            continue
        lines = [Counter(t.lines[i] for i in r) for t, r in zip((base, head), rows, strict=True)]
        if how[0] == how[1] and lines[0] == lines[1]:
            continue   # covered on both sides and the same: nothing to set aside
        for mine, r, state in zip(drop, rows, how, strict=True):
            if state == 'covered':
                mine |= r
        found.append({'screen': uh.label, 'base': how[0], 'head': how[1], 'rows': {'base': len(rows[0]), 'head': len(rows[1])}})
    return S.without(base, drop[0]), S.without(head, drop[1]), found
