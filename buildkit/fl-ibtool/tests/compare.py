"""compare.py: two compiled nibs by value. compare(ours, theirs), each a Nib or a values.Page, gives a list of (kind, class, key, words).

A nib is a graph of objects from object 0. Two nibs are walked together from there, so the numbers of objects, keys and values play no part.
kinds: missing (Apple has it, ours does not), extra, value, class, form (same number, stored as another type), order (a list with the same things in another
order), shared (one object of Apple's is several of ours or the other way round, for objects that are no plain values), broken.
`awake` is the order in which objects are told that the page is there (UINibObjectsKey).
The order of constraints in a list is told as `corder`: no order is kept for them by UIKit's layout."""
import collections
import difflib
import importlib.util
import struct
import sys

PLAIN = ('NSString', 'NSLocalizableString', 'NSNumber', 'NSData', 'NSMutableData', 'NSArray', 'NSMutableArray', 'NSDictionary', 'NSMutableDictionary', 'NSSet', 'NSMutableSet', 'UIColor', 'UIFont',
         'UIFontDescriptor', 'NSParagraphStyle', 'NSMutableParagraphStyle', 'NSShadow', 'NSNull', 'NSValue', 'NSDate', 'NSURL', 'NSLocale', 'NSCalendar', 'NSTimeZone', 'NSAttributedString', 'NSMutableAttributedString')
LISTS = ('NSArray', 'NSMutableArray', 'NSSet', 'NSMutableSet', 'NSOrderedSet')
DICTS = ('NSDictionary', 'NSMutableDictionary')


class Ref(int):
    pass


class Nib:
    def __init__(self, data):
        if data[:10] != b'NIBArchive':
            raise ValueError('no nib archive')
        self.data = data
        counts = struct.unpack_from('<8I', data, 18)
        objects, objects_at, keys, keys_at, values, values_at, classes, classes_at = counts
        names, kinds, all_values, kinds_of = [], [], [], []
        for _ in range(keys):
            size, keys_at = self.number(keys_at)
            names.append(data[keys_at:keys_at + size].decode())
            keys_at += size
        for _ in range(classes):
            size, classes_at = self.number(classes_at)
            more, classes_at = self.number(classes_at)
            fall = struct.unpack_from('<%dI' % more, data, classes_at)
            classes_at += 4 * more
            kinds.append((data[classes_at:classes_at + size].rstrip(b'\0').decode(), fall))
            classes_at += size
        kinds = [(name, tuple(kinds[one][0] for one in fall)) for name, fall in kinds]
        for _ in range(values):
            key, at = self.number(values_at)
            value, values_at = self.value(data[at], at + 1)
            all_values.append((names[key], value))
            kinds_of.append('f' if data[at] == 6 else 'd')
        self.objects, self.marks = [], []
        for _ in range(objects):
            name, at = self.number(objects_at)
            first, at = self.number(at)
            count, objects_at = self.number(at)
            self.objects.append((kinds[name][0], all_values[first:first + count], kinds[name][1]))
            self.marks.append(kinds_of[first:first + count])
        self.colours = self.colour(2)
        self.deep = self.colour(6)      # tells two buttons apart that differ only in their titles

    def number(self, at):
        number = shift = 0
        while True:
            byte = self.data[at]
            at, number, shift = at + 1, number | (byte & 127) << shift, shift + 7
            if byte & 128:
                return number, at

    def value(self, kind, at):
        data = self.data
        if kind < 4:
            return int.from_bytes(data[at:at + (1 << kind)], 'little', signed=True), at + (1 << kind)
        if kind in (4, 5, 9):
            return {4: False, 5: True, 9: None}[kind], at
        if kind == 8:
            size, at = self.number(at)
            return data[at:at + size], at + size
        if kind in (6, 7):
            return struct.unpack_from({6: '<f', 7: '<d'}[kind], data, at)[0], at + {6: 4, 7: 8}[kind]
        if kind == 10:
            return Ref(struct.unpack_from('<I', data, at)[0]), at + 4
        raise ValueError('value of kind %d' % kind)

    def colour(self, rounds):
        """What each object says, its references followed `rounds` steps: enough to find an object of one nib again in the other."""
        now = [hash((name, tuple((key, value) if not isinstance(value, Ref) else (key, '@') for key, value in values))) for name, values, _ in self.objects]
        for _ in range(rounds):
            now = [hash((name, tuple((key, now[value]) if isinstance(value, Ref) else (key, value) for key, value in values))) for name, values, _ in self.objects]
        return now

    def text(self, ref):
        for _, value in self.objects[ref][1]:
            if isinstance(value, bytes):
                return value.decode('utf-8', 'replace')
        return '?'

    def say(self, value, depth=2):
        if isinstance(value, Nib):
            return 'a nib'
        if isinstance(value, bytes):
            many = (len(value) - 1) // 8
            if value[:1] == b'\7' and len(value) == 8 * many + 1:
                return '(%s)' % ' '.join('%.17g' % one for one in struct.unpack_from('<%dd' % many, value, 1))
            if value[:10] == b'NIBArchive':
                return 'a nib'
            try:
                return repr(value.decode())[:120]
            except UnicodeDecodeError:
                return value.hex()[:120]
        if not isinstance(value, Ref):
            return repr(value)
        name, inside, _ = self.objects[value]
        if name in ('NSString', 'NSLocalizableString'):
            return ' '.join(self.say(one, depth) for _, one in inside)
        if not depth:
            return name
        return '%s(%s)' % (name, ', '.join('%s=%s' % (key.replace('UINibEncoderEmptyKey', ''), self.say(one, depth - 1)) for key, one in inside if key != 'NSInlinedValue')[:300])


def same_value(a, b):
    if type(a) is type(b):
        return a == b
    return False


class Compare:
    def __init__(self, ours, theirs):
        self.ours, self.theirs, self.found, self.pairs = ours, theirs, [], {}
        self.back, self.later = {}, [[], [], [], []]
        self.walk(Ref(0), Ref(0), '')
        # Pages first, then what names their objects: so an object is known by its place in the page before a constraint or an outlet is looked at.
        while any(self.later):
            line = next(one for one in self.later if one)
            now, line[:] = line[:], []
            for a, b, path in now:
                self.walk(a, b, path, True)

    def tell(self, kind, holder, key, words, path):
        self.found.append((kind, holder, key, words, path))

    def pair(self, a, b, holder, key, path):
        """One value of ours against one of Apple's."""
        if isinstance(a, Ref) and isinstance(b, Ref):
            when = 3 if key in ('UINibObjectsKey', 'UITraitStorages', 'UIDescendants') else 2 if key in ('UINibConnectionsKey', 'UINibTraitStorageListsKey', 'UINibVisibleWindowsKey') else 1 if 'onstraint' in key or key in ('NSFirstItem', 'NSSecondItem') else 0
            if when or self.later[0] is None:
                self.later[when].append((a, b, path + '.' + key))
                return None
            return self.walk(a, b, path + '.' + key)
        if isinstance(a, Ref) or isinstance(b, Ref):
            return self.tell('value', holder, key, 'ours %s, Apple %s' % (self.ours.say(a), self.theirs.say(b)), path)
        within = [Nib(one) if isinstance(one, bytes) and one[:10] == b'NIBArchive' else one for one in (a, b)]
        if all(isinstance(one, Nib) for one in within):
            for one in compare(*within):
                self.found.append((one[0], one[1], one[2], one[3], path + '.' + key + '/nib' + one[4]))
            return None
        if same_value(a, b):
            return None
        if all(isinstance(one, bytes) and one.startswith(b'UpstreamPlaceholder-') for one in (a, b)):
            return self.tell('number', holder, key, 'ours %s, Apple %s' % (self.ours.say(a), self.theirs.say(b)), path)
        both_numbers = all(isinstance(one, (int, float)) for one in (a, b))
        self.tell('form' if both_numbers and a == b else 'value', holder, key, 'ours %s %s, Apple %s %s' % (type(a).__name__, self.ours.say(a), type(b).__name__, self.theirs.say(b)), path)
        return None

    def walk(self, a, b, path, _=False):
        if (a, b) in self.pairs:
            return
        self.pairs[(a, b)] = path
        name, values, fall = self.ours.objects[a]
        their_name, their_values, their_fall = self.theirs.objects[b]
        if name != their_name:
            self.tell('class', their_name, '', 'ours %s, Apple %s' % (self.ours.say(a, 1), self.theirs.say(b, 1)), path)
            if name not in LISTS + DICTS or their_name not in LISTS + DICTS:
                return
        elif fall != their_fall:
            self.tell('form', name, '', 'stands in for it: ours %r, Apple %r' % (fall, their_fall), path)
        if their_name not in PLAIN:
            for table, here, there, whose in ((self.back.setdefault('a', {}), a, b, 'one of ours is two of Apple\'s'), (self.back.setdefault('b', {}), b, a, 'one of Apple\'s is two of ours')):
                if table.setdefault(here, there) != there:
                    self.tell('shared', their_name, '', whose, path)
        here = path + '/' + their_name
        if their_name in DICTS and name in DICTS:
            return self.table(values, their_values, their_name, here)
        lone, theirs_lone, items, their_items = {}, {}, [], []
        for source, table, listed in ((values, lone, items), (their_values, theirs_lone, their_items)):
            for key, value in source:
                if key == 'UINibEncoderEmptyKey' or (their_name in LISTS and name in LISTS and key.startswith('NS.object.')):
                    listed.append(value)
                else:       # Apple writes a key twice in one place: the second one is a key of its own here
                    while key in table:
                        key += ' again'
                    table[key] = value
        for key in theirs_lone:
            if key not in lone:
                self.tell('missing', their_name, key, 'Apple %s' % self.theirs.say(theirs_lone[key]), here)
            else:
                self.pair(lone[key], theirs_lone[key], their_name, key, here)
        for key in lone:
            if key not in theirs_lone:
                self.tell('extra', their_name, key, 'ours %s' % self.ours.say(lone[key]), here)
        if items or their_items:
            self.list(items, their_items, path if their_name not in ('NSSet', 'NSMutableSet', 'NSOrderedSet') else path + '/' + their_name + '.objects')
        return None

    def table(self, values, their_values, name, path):
        def read(nib, source):
            items, table = [value for key, value in source if key == 'UINibEncoderEmptyKey'], {}
            for key, value in zip(items[::2], items[1::2]):
                table[nib.say(key, 3)] = value
            return table, [key for key in source if key[0] != 'UINibEncoderEmptyKey'], [nib.say(one, 3) for one in items[::2]]
        ours, rest, order = read(self.ours, values)
        theirs, their_rest, their_order = read(self.theirs, their_values)
        if [one for one in rest] != [one for one in their_rest]:
            self.tell('form', name, '', 'ours %r, Apple %r' % (rest, their_rest), path)
        outside = [[key for key in some if key.startswith("'UpstreamPlaceholder-")] for some in (ours, theirs)]
        if len(outside[0]) == len(outside[1]) and outside[0]:
            # The numbers are given by each compiler as it likes: what they lead to is found by what it is.
            first, left = dict(ours), list(outside[0])
            for key in outside[1]:
                best = max(left, key=lambda one: (self.alike(first[one], theirs[key]), one == key))
                left.remove(best)
                ours[key] = first[best]
        for key, value in theirs.items():
            if key not in ours:
                self.tell('missing', name, key, 'Apple %s' % self.theirs.say(value), path)
            else:
                self.pair(ours[key], value, name, key, path)
        for key, value in ours.items():
            if key not in theirs:
                self.tell('extra', name, key, 'ours %s' % self.ours.say(value), path)
        if sorted(order) == sorted(their_order) and order != their_order:
            self.tell('dorder', name, '', 'the keys of a dictionary in another order', path)

    def list(self, items, their_items, path):
        """Two lists: what is the same is found first, then what is left is paired by its class, in order."""
        key = path.rsplit('.', 1)[-1]
        holder = path.rsplit('.', 1)[0].rsplit('/', 1)[-1] if '.' in path else ''

        def says(nib, one):
            return ('ref', nib.objects[one][0], nib.colours[one]) if isinstance(one, Ref) else ('value', type(one).__name__, one)

        ours, theirs = [says(self.ours, one) for one in items], [says(self.theirs, one) for one in their_items]
        pairs, left, their_left = [], [], []
        # When each has a partner that is the same to the depth of its words, those belong together.
        deep = [collections.defaultdict(list), collections.defaultdict(list)]
        for nib, its, where in ((self.ours, items, deep[0]), (self.theirs, their_items, deep[1])):
            for at, one in enumerate(its):
                if isinstance(one, Ref):
                    where[nib.deep[one]].append(at)
        known = {i: j for mark, at in deep[0].items() for i, j in zip(at, deep[1].get(mark, ())) if self.alike(items[i], their_items[j]) >= 0}
        met = set(known.values())
        ours = [('at', known[i]) if i in known else one for i, one in enumerate(ours)]
        theirs = [('at', j) if j in met else one for j, one in enumerate(theirs)]
        for tag, i, k, j, m in difflib.SequenceMatcher(None, ours, theirs, autojunk=False).get_opcodes():
            if tag == 'equal':
                pairs += zip(range(i, k), range(j, m))
            else:
                left += range(i, k)
                their_left += range(j, m)
        # What is not wholly the same, or stands elsewhere: the most alike of the same class together.
        pairs = [(i, j) for i, j in pairs if not isinstance(items[i], Ref) or self.alike(items[i], their_items[j]) >= 0]
        left = [i for i in range(len(items)) if i not in {one for one, _ in pairs}]
        their_left = [j for j in range(len(their_items)) if j not in {one for _, one in pairs}]
        marks = sorted(((self.alike(items[i], their_items[j]) if isinstance(items[i], Ref) and isinstance(their_items[j], Ref) else 1000 if ours[i] == theirs[j] else 0, -abs(i - j), i, j) for i in left for j in their_left if ours[i][:2] == theirs[j][:2]), reverse=True)
        for mark, _, i, j in marks:
            if mark >= 0 and i in left and j in their_left:
                pairs.append((i, j))
                left.remove(i)
                their_left.remove(j)
        pairs.sort(key=lambda one: one[1])
        moved = [one for one, _ in pairs] != sorted(one for one, _ in pairs)
        if moved and holder not in ('NSSet', 'NSMutableSet') and not path.endswith('UIRelationshipCandidates'):     # a set has no order
            wanted = {self.theirs.objects[one][0] if isinstance(one, Ref) else '' for one in their_items}
            self.tell('corder' if wanted <= {'NSLayoutConstraint'} else 'awake' if key == 'UINibObjectsKey' else 'order', holder, key, 'ours %s, Apple %s' % (self.names(self.ours, items), self.names(self.theirs, their_items)), path)
        for one in their_left:
            self.tell('missing', holder, key + '[]', 'Apple %s' % self.theirs.say(their_items[one]), path)
        for one in left:
            self.tell('extra', holder, key + '[]', 'ours %s' % self.ours.say(items[one]), path)
        for one, other in pairs:
            self.pair(items[one], their_items[other], holder, key + '[]', path + '[%d]' % other)

    def alike(self, a, b):
        """How much an object of ours is like one of Apple's; under 0 when one of them already belongs to another."""
        if self.back.get('a', {}).get(a) is not None or self.back.get('b', {}).get(b) is not None:
            return 1000 if self.back.get('a', {}).get(a) == b else -1
        mark, theirs = 100 * (self.ours.colours[a] == self.theirs.colours[b]) + 400 * (self.ours.deep[a] == self.theirs.deep[b]), dict(self.theirs.objects[b][1])
        for key, value in self.ours.objects[a][1]:
            if key not in theirs:
                continue
            other = theirs[key]
            if isinstance(value, Ref) and isinstance(other, Ref):
                known = self.back.get('a', {}).get(value)
                mark += 6 if known is not None and known == other else 0 if known is not None else self.ours.colours[value] == self.theirs.colours[other]
            else:
                mark += 2 * same_value(value, other)
        return mark

    @staticmethod
    def names(nib, items):
        return ' '.join(nib.objects[one][0] if isinstance(one, Ref) else repr(one) for one in items)[:200]


def compare(ours, theirs):
    a, b = ours, theirs
    walked = Compare(a, b)
    found = walked.found
    seen, their_seen = {one for one, _ in walked.pairs}, {one for _, one in walked.pairs}
    if not found and (len(seen) != len(a.objects) or len(their_seen) != len(b.objects)):
        lost = [b.objects[one][0] for one in range(len(b.objects)) if one not in their_seen]
        more = [a.objects[one][0] for one in range(len(a.objects)) if one not in seen]
        if sorted(lost) != sorted(more):
            found.append(('unused', '', '', 'objects nothing leads to: ours %r, Apple %r' % (more, lost), ''))
    if not found and len(a.objects) != len(b.objects):
        found.append(('copies', '', '', 'plain values: ours has %d objects, Apple %d' % (len(a.objects), len(b.objects)), ''))
    return found


if __name__ == '__main__':
    for one in compare(*(Nib(open(name, 'rb').read()) for name in sys.argv[1:3])):
        print('%-8s %s %s: %s   @%s' % one)
