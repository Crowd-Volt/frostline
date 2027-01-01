"""nib.py FILE.nib | FOLDER.storyboardc: what a compiled page holds, one line for each object, for smoke.sh. The same lines come out of the files of Xcode's ibtool.
A nib archive is a list of objects, each a class with keys and values; an object that a value names is told by its class, a text, a font, a colour, a number and a list by what is in it."""
import pathlib
import struct
import sys

INLINE = ('NSArray', 'NSMutableArray', 'NSDictionary', 'NSMutableDictionary', 'NSNumber', 'NSParagraphStyle', 'NSMutableParagraphStyle', 'NSShadow', 'UIColor', 'UIFont', 'UIFontDescriptor')
TEXTS = ('NSString', 'NSLocalizableString', 'NSData', 'NSMutableData')


class Reference(int):
    pass


class Page:
    def __init__(self, data):
        if data[:10] != b'NIBArchive':
            sys.exit('this is no nib archive')
        self.data, self.nested = data, []
        objects, objects_at, keys, keys_at, values, values_at, classes, classes_at = struct.unpack_from('<8I', data, 18)
        self.keys, self.classes, self.values, self.objects = [], [], [], []
        for _ in range(keys):
            size, keys_at = self.number(keys_at)
            self.keys.append(data[keys_at:keys_at + size].decode())
            keys_at += size
        for _ in range(classes):
            size, classes_at = self.number(classes_at)
            more, classes_at = self.number(classes_at)
            classes_at += 4 * more
            self.classes.append(data[classes_at:classes_at + size].rstrip(b'\0').decode())
            classes_at += size
        for _ in range(values):
            key, at = self.number(values_at)
            value, values_at = self.value(data[at], at + 1)
            self.values.append((self.keys[key], value))
        for _ in range(objects):
            name, at = self.number(objects_at)
            first, at = self.number(at)
            count, objects_at = self.number(at)
            self.objects.append((self.classes[name], self.values[first:first + count]))

    def number(self, at):
        number = shift = 0
        while True:
            byte = self.data[at]
            at, number, shift = at + 1, number | (byte & 127) << shift, shift + 7
            if byte & 128:
                return number, at

    def value(self, kind, at):
        if kind < 4:
            return int.from_bytes(self.data[at:at + (1 << kind)], 'little', signed=True), at + (1 << kind)
        if kind in (4, 5, 9):
            return {4: False, 5: True, 9: None}[kind], at
        if kind == 8:
            size, at = self.number(at)
            return self.data[at:at + size], at + size
        shape = {6: '<f', 7: '<d', 10: '<I'}[kind]
        value, = struct.unpack_from(shape, self.data, at)
        return Reference(value) if kind == 10 else value, at + struct.calcsize(shape)

    def say(self, value, depth=4):
        if isinstance(value, bytes):
            many = (len(value) - 1) // 8     # a rectangle, a size: a 7 and its doubles
            return '(%s)' % ' '.join('%g' % one for one in struct.unpack_from('<%dd' % many, value, 1)) if value[:1] == b'\7' and len(value) == 8 * many + 1 else value.hex()
        if not isinstance(value, Reference):
            return '%.3f' % value if isinstance(value, float) else str(value)
        name, inside = self.objects[value]
        if any(isinstance(one, bytes) and one[:10] == b'NIBArchive' for _, one in inside):
            self.nested += Page(inside[0][1]).lines()     # the page of a cell
            return 'a nib'
        if name in TEXTS:
            return ' '.join(repr(one.decode('utf-8', 'replace')) if isinstance(one, bytes) else self.say(one, depth) for _, one in inside)
        if name not in INLINE or not depth:
            return name
        listed = [self.say(one, depth - 1) if key == 'UINibEncoderEmptyKey' else '%s=%s' % (key, self.say(one, depth - 1)) for key, one in (inside if 'Array' in name or 'Dictionary' in name else sorted(inside, key=lambda one: one[0])) if key != 'NSInlinedValue']
        if 'Dictionary' in name:
            return '%s{%s}' % (name, ', '.join(sorted(map(': '.join, zip(listed[::2], listed[1::2])))))
        # The order of these three lists is Interface Builder's own.
        return '%s(%s)' % (name, ', '.join(sorted(listed) if set(listed) & {'NSLayoutConstraint', 'UIProxyObject', 'UIRuntimeOutletConnection'} else listed))

    def lines(self):
        lines = ['%s: %s' % (name, ', '.join('%s=%s' % (key, self.say(value)) for key, value in sorted(inside, key=lambda one: one[0])))
                 for name, inside in self.objects if name not in INLINE + TEXTS]
        return sorted(lines) + ['  ' + line for line in self.nested]


if __name__ == '__main__':
    path = pathlib.Path(sys.argv[1])
    for file in sorted(path.glob('*.nib')) if path.is_dir() else [path]:
        print('== ' + file.name)
        print('\n'.join(Page(file.read_bytes()).lines()))
