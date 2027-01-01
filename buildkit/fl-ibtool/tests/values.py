"""values.py: a compiled page as words and numbers, and back: every object with its class, its keys and its values, nothing else of the file.

An object stands where it is used, `Class(key=value ...)`; one that is used twice or more has a number, `&3=Class(...)`, and is named by `&3`.
@"text" is a string object, [ ] an array and { } a dictionary with their things in order.
Values: 12 a whole number, 0.5f and 0.5d a float and a double, T F nil, "text", (0 0 20 10) doubles, x0aff bytes, nib[...] a page within a page."""
import collections
import json
import re
import struct

import compare

TOKEN = re.compile(r'\s*(?:(&\d+)(=?)|@("(?:[^"\\]|\\.)*")|([\[{])|("(?:[^"\\]|\\.)*")|(nib\[)|x([0-9a-f]*)(?=[\s)\]}])|(\((?:[^()"=]*)\))|(-?(?:inf|nan|\d[^\s)\]}]*))|(T|F|nil)(?=[\s)\]}])|([^\s()"=\]}]+)\()')
KEY = re.compile(r'\s*(?:("(?:[^"\\]|\\.)*")|([^\s()"=]*))=')
SHORT = {'UINibEncoderEmptyKey': ''}
BRACKETS = {'NSArray': '[]', 'NSDictionary': '{}'}
SPACE = re.compile(r'\s*')


def utf8(value):
    try:
        return isinstance(value, bytes) and value.decode() is not None
    except UnicodeDecodeError:
        return False


def number(value, mark):
    if mark == 'd':
        return repr(value).removesuffix('.0') + 'd'
    for digits in range(1, 18):
        words = '%.*g' % (digits, value)
        if struct.pack('<f', float(words)) == struct.pack('<f', value):
            return words + 'f'
    return repr(value) + 'f'


def scalar(value, mark):
    if value is None or isinstance(value, bool):
        return {None: 'nil', True: 'T', False: 'F'}[value]
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return number(value, mark)
    if value[:10] == b'NIBArchive':
        return 'nib[\n' + write(compare.Nib(value)) + ']'
    many = (len(value) - 1) // 8
    if value[:1] == b'\7' and len(value) == 8 * many + 1:
        plain = [repr(one).removesuffix('.0') for one in struct.unpack('<%dd' % many, value[1:])]
        if struct.pack('<%dd' % many, *map(float, plain)) == value[1:]:
            return '(%s)' % ' '.join(plain)
    try:
        return json.dumps(value.decode(), ensure_ascii=False)
    except UnicodeDecodeError:
        return 'x' + value.hex()


def write(nib):
    used = collections.Counter(value for _, values, _ in nib.objects for _, value in values if isinstance(value, compare.Ref))
    used[0] += 2
    names, done, out = {}, set(), []

    def say(ref):
        if ref in names:
            return '&%d' % names[ref]
        name, values, fall = nib.objects[ref]
        done.add(ref)
        mark = ''
        if used[ref] != 1:
            names[ref] = len(names)
            mark = '&%d=' % names[ref]
        if name == 'NSString' and [key for key, _ in values] == ['NS.bytes'] and not fall and utf8(values[0][1]):
            return mark + '@' + json.dumps(values[0][1].decode(), ensure_ascii=False)
        if name in BRACKETS and not fall and values[:1] == [('NSInlinedValue', True)] and all(key == 'UINibEncoderEmptyKey' and isinstance(one, compare.Ref) for key, one in values[1:]):
            return mark + BRACKETS[name][0] + ' '.join(say(one) for _, one in values[1:]) + BRACKETS[name][1]
        words = []
        for (key, value), kind in zip(values, nib.marks[ref]):
            key = SHORT.get(key, key)
            key = key if re.fullmatch(r'[^\s()"=]*', key) else json.dumps(key)
            words.append('%s=%s' % (key, say(value) if isinstance(value, compare.Ref) else scalar(value, kind)))
        return '%s%s%s(%s)' % ('' if name in compare.PLAIN else '\n', mark, '|'.join((name,) + fall), ' '.join(words))
    for ref in range(len(nib.objects)):
        # what nothing leads to, or only a ring of its own, stands on a line of its own
        if ref not in done and (not ref or not used[ref]):
            out.append(say(ref).strip('\n'))
    for ref in range(len(nib.objects)):
        if ref not in done:
            out.append(say(ref).strip('\n'))
    return '\n'.join(out) + '\n'


class Page(compare.Nib):
    """What compare.compare reads, made from the words."""
    def __init__(self, words, at=0, end=''):
        self.words, self.objects, self.names = words, [], {}
        while True:
            at = SPACE.match(words, at).end()
            if words[at:at + 1] == end or at >= len(words):
                break
            _, at = self.read(at)
        self.at = at + len(end)
        self.objects = [tuple(one) for one in self.objects]
        self.colours, self.deep = self.colour(2), self.colour(6)

    def read(self, at):
        found = TOKEN.match(self.words, at)
        if not found:
            raise ValueError('not a value: %r' % self.words[at:at + 60])
        at = found.end()
        known, new, string, open_, text, nib, raw, doubles, plain, word, name = found.groups()
        if known and not new:
            return self.place(int(known[1:])), at
        if known:
            ref, found = self.place(int(known[1:])), TOKEN.match(self.words, at)
            string, open_, name, at = found[3], found[4], found[11], found.end()
        elif string or open_ or name:
            self.objects.append(None)
            ref = compare.Ref(len(self.objects) - 1)
        if string:
            self.objects[ref] = ('NSString', [('NS.bytes', json.loads(string).encode())], ())
            return ref, at
        if open_:
            return self.row('NSArray' if open_ == '[' else 'NSDictionary', ref, at)
        if name:
            return self.thing(name, ref, at)
        if text:
            return json.loads(text).encode(), at
        if nib:
            inner = Page(self.words, at, ']')
            return inner, inner.at
        if raw is not None:
            return bytes.fromhex(raw), at
        if doubles:
            many = [float(one) for one in doubles[1:-1].split()]
            return b'\7' + struct.pack('<%dd' % len(many), *many), at
        if word:
            return {'T': True, 'F': False, 'nil': None}[word], at
        if plain[-1] == 'd':
            return float(plain[:-1]), at
        if plain[-1] == 'f' and plain[-3:] != 'inf':
            return struct.unpack('<f', struct.pack('<f', float(plain[:-1])))[0], at
        return int(plain), at

    def place(self, number):
        if number not in self.names:
            self.objects.append(None)
            self.names[number] = compare.Ref(len(self.objects) - 1)
        return self.names[number]

    def row(self, name, ref, at):
        values = [('NSInlinedValue', True)]
        while True:
            at = SPACE.match(self.words, at).end()
            if self.words[at] == BRACKETS[name][1]:
                self.objects[ref] = (name, values, ())
                return ref, at + 1
            value, at = self.read(at)
            values.append(('UINibEncoderEmptyKey', value))

    def thing(self, name, ref, at):
        name, *fall = name.split('|')
        values = []
        while True:
            at = SPACE.match(self.words, at).end()
            if self.words[at] == ')':
                self.objects[ref] = (name, values, tuple(fall))
                return ref, at + 1
            found = KEY.match(self.words, at)
            key = json.loads(found[1]) if found[1] else found[2] or 'UINibEncoderEmptyKey'
            value, at = self.read(found.end())
            values.append((key, value))
