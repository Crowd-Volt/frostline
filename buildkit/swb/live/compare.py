"""Does the finished app show what the live one did? Both are looked at several times (looks), and the app's own library says where its page stands (door.places())."""
import difflib
import math


def verdict(before, after):
    """Does the finished app, AFTER, show what the live one, BEFORE, did? Each is a list of several looks at the same screen (steady()), or a dict with these
    'looks' and the 'places' of its page (door.places()). AFTER has as 'other' the boxes in which the two pictures differ, but for left_out(); None: nobody
    could compare them. An icon, a colour, a font: no row tells of it."""
    before, after = (dict(looks=side) if isinstance(side, list) else side for side in (before, after))
    a, b = steady(before['looks'], after['looks'])
    p, q = (side.get('places') or {} for side in (before, after))
    pages = scrolled(p, q)
    left, right, unclear = apart(a, b, pages, p.get('keyboard'), q.get('keyboard'))
    but = []
    far = max(pages, key=lambda s: abs(s[3]) + abs(s[4]), default=None)
    if far and (far[3] or far[4]):
        where = 'to another place' if far[3] else '%d points further %s' % (abs(far[4]), 'down' if far[4] < 0 else 'up')
        but.append('its page is scrolled %s, and compared is what both show' % where)
    if left or right:
        return dict(state='differs', what=differences(left, right), but=but)
    if after.get('other'):
        return dict(state='differs', what=['another picture %s' % ' and '.join(dict.fromkeys(named(box, b) for box in after['other'][:5]))], but=but)
    if unclear:
        which = ', '.join(repr(row[0]) for row in unclear[:3])
        return dict(state='replaced', why='its page is scrolled to another place, and nobody can tell whether %s belongs to the page or to a bar above it' % which)
    if 'other' in after and after['other'] is None:
        but.append('their pictures could not be compared, only what stands in them')
    return dict(state='confirmed', but=but)


def named(box, rows):
    """Where a box is, in words: by the smallest thing that lies there, or the next one to it."""
    x, y, w, h = box
    rows = [row for row in rows if len(row) == 5 and row[0]]
    over = [row for row in rows if min(x + w, row[1] + row[3]) > max(x, row[1]) and min(y + h, row[2] + row[4]) > max(y, row[2])]
    near = min(over, key=lambda r: r[3] * r[4]) if over else min(rows, key=lambda r: abs(r[1] + r[3] / 2 - x - w / 2) + abs(r[2] + r[4] / 2 - y - h / 2), default=None)
    return '%sat %d, %d (%d by %d points)' % ('%s %r, ' % ('of' if over else 'near', near[0]) if near else '', x, y, w, h)


def left_out(before, places):
    """The boxes in which two pictures may differ for another reason than the code: what the live app moved by itself (BEFORE's 'moves'), the keyboard and the
    caret, the text field where only one of the two has the keyboard, and a page that stands at another place in the finished app (PLACES): there only what it
    shows is compared."""
    p, q = before.get('places') or {}, places or {}
    boxes = [*(before.get('moves') or []), p.get('caret'), q.get('caret')]
    # Its glass changes what lies some points above its frame too
    boxes += [[k[0], k[1] - 16, k[2], k[3] + 16] for k in (p.get('keyboard'), q.get('keyboard')) if k and k[3] > 0]
    if bool(p.get('field')) != bool(q.get('field')):
        boxes += [p.get('field'), q.get('field')]
    boxes += [s[0] for s in scrolled(p, q) if s[3] or s[4]]
    ends = [(max(0, math.floor(b[0])), max(0, math.floor(b[1])), math.ceil(b[0] + b[2]), math.ceil(b[1] + b[3])) for b in boxes if b and b[2] > 0 and b[3] > 0]
    return [[x, y, to - x, down - y] for x, y, to, down in ends if to > x and down > y]


def always(looks):
    """Of several looks, each a list of boxes, those that are there in every one: what is only there at times moves by itself. None when one of the looks could
    not be had."""
    if None in looks or not looks:
        return None
    meets = lambda a, b: min(a[0] + a[2], b[0] + b[2]) > max(a[0], b[0]) and min(a[1] + a[3], b[1] + b[3]) > max(a[1], b[1])
    return [box for box in looks[0] if all(any(meets(box, other) for other in look) for look in looks[1:])]


def scrolled(a, b):
    """The scroll views of two apps, from their places A and B: [(where it is, what is open of it in A, and in B, how far what it holds stands from there in B:
    x, y)], an inner one after the one around it. One that is not in both, or stands somewhere else itself, is left out. Empty when nobody said it."""
    a, b = a.get('scrolled') or [], b.get('scrolled') or []
    far = lambda x, y, i: d if abs(d := y['zero'][i] - x['zero'][i]) >= 1 else 0
    where = lambda side: [tuple(round(v) for v in s['all']) for s in side]
    both = [(a[m.a + i], b[m.b + i]) for m in difflib.SequenceMatcher(None, where(a), where(b), autojunk=False).get_matching_blocks() for i in range(m.size)]
    return [(y['all'], x['open'], y['open'], far(x, y, 0), far(x, y, 1)) for x, y in both]


def apart(before, after, pages, keyboard, other_keyboard):
    """Two screens (rows [label, x, y, width, height]) without what is in both, also where PAGES says that it stands at another place now, and without what
    cannot be seen in the other one: scrolled away, or behind a keyboard. Rows below the screen are listed too. A row under a bar is the bar's, or the page's
    and scrolled there: the third list has those that nobody can tell of."""
    left, right = list(before), list(after)
    ends = [max((p[0][i] + p[0][i + 2] for p in pages), default=9999) for i in (0, 1)]

    def seen(row):
        return max(row[1], 0), max(row[2], 0), min(row[1] + row[3], ends[0]), min(row[2] + row[4], ends[1])

    def holds(box, row):  # the middle of what can be seen of it
        x, y, to, down = seen(row)
        return bool(box) and x < to and y < down and box[0] <= (x + to) / 2 < box[0] + box[2] and box[1] <= (y + down) / 2 < box[1] + box[3]

    def around(row, which):
        return next((p for p in reversed(pages) if len(row) == 5 and holds(p[which], row)), None)

    def there(row, page, way):
        return [row[0], row[1] + way * page[3], row[2] + way * page[4], *row[3:]]

    def whole(row, box):
        return row[1] >= box[0] - 1 and row[2] >= box[1] - 1 and row[1] + row[3] <= box[0] + box[2] + 1 and row[2] + row[4] <= box[1] + box[3] + 1

    def meet(which):
        for row in list(left):
            page = around(row, which)
            want = page and (page[3] or page[4]) and there(row, page, 1)
            other = want and next((o for o in right if o[0] == row[0] and len(o) == 5 and all(abs(x - y) <= 1 for x, y in zip(o[1:], want[1:]))), None)
            if other:
                left.remove(row)
                right.remove(other)

    meet(1)  # first what surely is the page's: rows that look the same would else be taken for each other
    for row in list(left):
        if row in right:
            left.remove(row)
            right.remove(row)
    meet(0)
    unclear = []

    def rest(rows, way, mine, others):
        sure = []
        for row in rows:
            if len(row) == 5 and (holds(keyboard, row) or holds(other_keyboard, row) or pages and (seen(row)[0] >= seen(row)[2] or seen(row)[1] >= seen(row)[3])):
                continue
            page = around(row, 0)
            if not page or not (page[3] or page[4]) or whole(there(row, page, way), page[others]):
                sure.append(row)
            elif not holds(page[mine], row):
                unclear.append(row)
        return sure

    return rest(left, 1, 1, 2), rest(right, -1, 2, 1), unclear


def steady(before, after):
    """Two screens, each looked at several times, without the places of what moves by itself (a button that pulses, a clock): that such a thing is there still
    counts."""

    def rows(looks):
        return [[tuple(row) for row in look] for look in looks]

    before, after = rows(before), rows(after)
    moving = {row[0] for looks in (before, after) for look in looks for row in set(look) ^ set(looks[0])}
    return [[list(row) if row[0] not in moving else [row[0]] for row in looks[-1]] for looks in (before, after)]


def differences(before, after):
    """What a person would say of two screens ([label, x, y, width, height] for each thing on them): what is only on one, and what moved."""
    a, b = ({tuple(row[1:]) + (row[0],) for row in side} for side in (before, after))
    gone, new = [r[-1] for r in sorted(a - b)], [r[-1] for r in sorted(b - a)]
    moved = [name for name in gone if name in new]
    said = []
    for words, names in (
        ('only the live app shows', [n for n in gone if n not in moved]),
        ('only the finished app shows', [n for n in new if n not in moved]),
        ('at another place or size', moved),
    ):
        if names:
            said.append(
                '%s: %s'
                % (
                    words,
                    ', '.join(repr(n) for n in dict.fromkeys(names))
                    if len(set(names)) < 6
                    else ', '.join(repr(n) for n in list(dict.fromkeys(names))[:5]) + ' and %d more' % (len(set(names)) - 5),
                )
            )
    return said
