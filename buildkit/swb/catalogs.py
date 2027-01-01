# Adapted from x86Sim (https://github.com/x86sim/x86sim), tools/launcher/core/src/dev/ship/car.rs at 2796f121. GPL-3.0-or-later; its copyright line stands in NOTICE.
"""Whether the tables inside an Assets.car, a compiled asset catalog, agree with each other. Two faults that a compiler other than Apple's can make, and that iOS itself does not mind:

  - BITMAPKEYS has a row for each picture, which says for each property the values that its renditions have, one bit for each. It has to fit the renditions.
  - A picture is packed in pieces. The width of a row that its header names has to fit what the pieces unpack to.

Apple's own tool refuses such a file. No fault here is no word of Apple's that the file is right."""
import struct

MOST = 3                                                                    # of one kind that are named one by one
IDENTIFIER, SCALE, LANGUAGE, SCREEN, LOOK = 17, 12, 13, 16, 7                # numbers of properties in KEYFORMAT
ANY = 1, 2, 6, 7, IDENTIFIER                                                # Apple's tool writes all bits for these, whatever the renditions have
SCREENS = {0: 0, 568: 1, 569: 2, 570: 3, 2732: 4, 163: 5, 2420: 7, 2752: 8, 2034: 9, 2224: 10, 2436: 11, 2688: 12, 2622: 13, 2868: 14, 2388: 15, 1792: 16, 32401: 17, 2340: 18,
           2778: 19, 2360: 20, 2160: 21, 2532: 22, 2266: 25, 2556: 29, 2796: 30, 2736: 31}      # the bit of each screen, from accord (NOTICE)


class Unreadable(ValueError):
    pass


def number(data, at, form='<I'):
    if at < 0 or at + 4 > len(data):
        raise Unreadable('it ends in the middle of a table')
    return struct.unpack_from(form, data, at)[0]


class Store:
    """The container, a BOMStore: numbered blocks, and names for some of them. Its numbers have the high byte first."""

    def __init__(self, data):
        if data[:8] != b'BOMStore':
            raise Unreadable('it is no BOMStore file')
        self.data, self.names = data, {}
        index, names = number(data, 16, '>I'), number(data, 24, '>I')
        count = number(data, index, '>I')
        if index + 4 + 8 * count > len(data):
            raise Unreadable('its index names %d blocks and ends before them' % count)
        self.blocks = [struct.unpack_from('>II', data, index + 4 + 8 * one) for one in range(count)]
        at = names + 4
        for _ in range(number(data, names, '>I')):
            if at + 5 > len(data):
                raise Unreadable('its table of names is cut off')
            length = data[at + 4]
            self.names[data[at + 5:at + 5 + length].decode('latin-1')] = number(data, at, '>I')
            at += 5 + length

    def block(self, one):
        if one >= len(self.blocks):
            raise Unreadable('it names block %d, which it does not have' % one)
        at, size = self.blocks[one]
        if at + size > len(self.data):
            raise Unreadable('block %d ends behind the file' % one)
        return self.data[at:at + size]

    def named(self, name):
        if name not in self.names:
            raise Unreadable('it has no %s' % name)
        return self.block(self.names[name])

    def leaves(self, name):
        """[(key block, value block)] of the tree NAME, in order"""
        head = self.named(name)
        if head[:4] != b'tree':
            raise Unreadable('%s is no tree' % name)
        node, found, seen = number(head, 8, '>I'), [], set()
        while True:
            if node in seen:
                raise Unreadable('the tree %s runs in a circle' % name)
            seen.add(node)
            block = self.block(node)
            leaf, count = divmod(number(block, 0, '>I'), 65536)
            if not leaf:
                node = number(block, 12, '>I')
                continue
            found += [(number(block, 16 + 8 * one, '>I'), number(block, 12 + 8 * one, '>I')) for one in range(count)]
            node = number(block, 4, '>I')
            if not node:
                return found


def unpacked(data):
    """How many bytes the LZFSE stream DATA unpacks to, by the heads of its blocks. None when that cannot be told."""
    at, total = 0, 0
    while at + 4 <= len(data):
        kind = data[at:at + 4]
        if kind == b'bvx$':
            return total
        if kind == b'bvx-' and at + 8 <= len(data):
            size = number(data, at + 4)
            total, at = total + size, at + 8 + size
        elif kind == b'bvxn' and at + 12 <= len(data):
            total, at = total + number(data, at + 4), at + 12 + number(data, at + 8)
        elif kind == b'bvx2' and at + 32 <= len(data):
            first, second, third = struct.unpack_from('<QQQ', data, at + 8)
            total, at = total + number(data, at + 4), at + (third & 0xffffffff) + (first >> 20 & 0xfffff) + (second >> 40 & 0xfffff)
        else:
            return None
    return None


def name_of(rendition):
    return rendition[40:168].split(b'\0', 1)[0].decode(errors='replace')


def bits(kind, values):
    """The word that belongs in a row for the property KIND when the renditions have VALUES of it. None when that cannot be told."""
    if kind in ANY:
        return 0xffffffff
    if kind == LANGUAGE:
        values = {int(value != 0) for value in values}
    elif kind == SCREEN:
        values = {SCREENS.get(value, 32) for value in values}
    return None if max(values) > 31 else sum(1 << value for value in values)


def rows(store):
    """Sentences about BITMAPKEYS"""
    form = store.named('KEYFORMAT')
    count = number(form, 8)
    kinds = [number(form, 12 + 4 * one) for one in range(count)]
    if IDENTIFIER not in kinds or SCALE not in kinds:
        return ['its KEYFORMAT names no identifier or no scale']
    values, plain = {}, set()                                               # PLAIN: those that have a rendition which is no atlas of symbols
    for key, value in store.leaves('RENDITIONS'):
        key, rendition = store.block(key), store.block(value)
        tokens = struct.unpack_from('<%dH' % (len(key) // 2), key)
        if len(tokens) < count:
            raise Unreadable('the key of a rendition is too short')
        one = tokens[kinds.index(IDENTIFIER)]
        for there, token in zip(values.setdefault(one, [set() for _ in kinds]), tokens):
            there.add(token)
        if rendition[:4] != b'ISTC' or not rendition[40:].startswith(b'ZZZZPackedAsset'):
            plain.add(one)
    if not values:
        return ['it holds no renditions']
    if 'BITMAPKEYS' not in store.names:
        return ['it has renditions and no BITMAPKEYS']
    wrong, seen = [], set()
    for one, value in store.leaves('BITMAPKEYS'):                           # the key of this tree is the identifier itself
        one &= 0xffff
        seen.add(one)
        block = store.block(value)
        if one not in values:
            wrong.append('BITMAPKEYS has a row for the picture %d, which has no renditions' % one)
            continue
        there = struct.unpack_from('<%dI' % (len(block) // 4), block)
        if there[:4] != (1, 0, 4 * (count + 1), count) or len(there) != 4 + count:
            wrong.append('the row of the picture %d in BITMAPKEYS has another form than KEYFORMAT asks for' % one)
            continue
        off = [kind for kind, word, those in zip(kinds, there[4:], values[one]) if bits(kind, those) not in (None, word)]
        if off:
            wrong.append('the row of the picture %d in BITMAPKEYS does not fit its renditions (property %s)' % (one, ', '.join(map(str, off))))
    told = wrong[:MOST] + ['%d rows of BITMAPKEYS are wrong in all' % len(wrong)] * (len(wrong) > MOST)
    missing = sorted(plain - seen)
    return told + ['BITMAPKEYS has no row for the pictures %s' % ', '.join(map(str, missing[:5]))] * bool(missing)


def pieces(rendition):
    """What is wrong with the pieces of one picture, or None. Other forms than the one with pieces are not looked at."""
    height, body, at, width = number(rendition, 16), 184 + number(rendition, 168), 184, None
    while at + 8 <= body:
        kind, size = number(rendition, at), number(rendition, at + 4)
        if kind == 1007 and size == 4:
            width = number(rendition, at + 8)
        at += 8 + size
    if rendition[body:body + 4] != b'MLEC' or number(rendition, body + 8) != 4 or rendition[body + 16:body + 20] != b'KCBC':
        return None
    if width is None:
        return 'does not say how wide its rows are'
    at, total = body + 16, 0
    for piece in range(number(rendition, body + 12)):
        if rendition[at:at + 4] != b'KCBC':
            return 'has no piece %d' % piece
        lines, size = number(rendition, at + 12), number(rendition, at + 16)
        there = unpacked(rendition[at + 20:at + 20 + size])
        if there != lines * width:
            return 'has a piece %d of %d rows that unpacks to %s bytes and not to %d' % (piece, lines, there, lines * width)
        total, at = total + lines, at + 20 + size
    return None if total == height else 'has pieces for %d rows and is %d high' % (total, height)


def wrong(data):
    """Sentences about what does not fit in the Assets.car DATA, none when all does"""
    try:
        store = Store(data)
        for name in 'CARHEADER', 'KEYFORMAT', 'RENDITIONS', 'FACETKEYS':
            store.named(name)
        told, broken = rows(store), []
        for _, value in store.leaves('RENDITIONS'):
            rendition = store.block(value)
            if rendition[:4] == b'ISTC' and len(rendition) >= 188:
                why = pieces(rendition)
                if why:
                    broken.append('the picture %s %s' % (name_of(rendition), why))
        return told + broken[:MOST] + ['%d pictures are wrong in all' % len(broken)] * (len(broken) > MOST)
    except (Unreadable, struct.error) as error:
        return ['it cannot be read: %s' % error]


def facet(data, name):
    """[(the name of its file, width, height, whether it is for the usual look, neither dark nor tinted)] of the pictures that the Assets.car DATA has under NAME"""
    try:
        store = Store(data)
        said = next((store.block(value) for key, value in store.leaves('FACETKEYS') if store.block(key).split(b'\0')[0] == name.encode()), None)
        if said is None or len(said) < 6:
            return []
        pairs = dict(struct.iter_unpack('<HH', said[6:6 + 4 * struct.unpack_from('<H', said, 4)[0]]))
        form, found = store.named('KEYFORMAT'), []
        kinds = [number(form, 12 + 4 * one) for one in range(number(form, 8))]
        for key, value in store.leaves('RENDITIONS'):
            key, rendition = store.block(key), store.block(value)
            properties = dict(zip(kinds, struct.unpack_from('<%dH' % (len(key) // 2), key)))
            if properties.get(IDENTIFIER) == pairs.get(IDENTIFIER) and rendition[:4] == b'ISTC' and len(rendition) >= 168:
                found.append((name_of(rendition), *struct.unpack_from('<II', rendition, 12), not properties.get(LOOK)))
        return found
    except (Unreadable, struct.error):
        return []


def pictures(data):
    """{(width, height)} of the pictures in the Assets.car DATA, as far as it can be read"""
    try:
        store = Store(data)
        found = [store.block(value) for _, value in store.leaves('RENDITIONS')]
        return {struct.unpack_from('<II', one, 12) for one in found if one[:4] == b'ISTC' and len(one) >= 20}
    except (Unreadable, struct.error):
        return set()
