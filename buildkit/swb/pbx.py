"""Reads project.pbxproj, the file in which an .xcodeproj keeps its project: an old property list of objects that name each other by identifier."""
import os
import re

TOKEN = re.compile(r'\s*(?://[^\n]*|/\*.*?\*/|("(?:[^"\\]|\\.)*")|([{}();=,])|([^\s{}();=,"]+))', re.S)
ESCAPES = {'a': '\a', 'b': '\b', 'f': '\f', 'n': '\n', 'r': '\r', 't': '\t', 'v': '\v', '"': '"', "'": "'", '\\': '\\'}


class NotAProject(ValueError):
    pass


def unescape(text):
    """A quoted string's value: C's escapes, three octal digits, and \\U with four hexadecimal ones, of which two can be one character."""
    def one(found):
        word = found[1]
        if word in ('u', 'U'):
            raise NotAProject('\\%s without four hexadecimal digits' % word)
        if word[0] in 'uU':
            return b''.join(int(unit, 16).to_bytes(2, 'big') for unit in re.findall(r'\\[uU]([0-9A-Fa-f]{4})', found[0])).decode('utf-16-be', 'surrogatepass')
        if word in ESCAPES:
            return ESCAPES[word]
        if word.isdigit():
            return chr(int(word, 8))
        raise NotAProject('unknown escape \\%s' % word)
    return re.sub(r'\\((?:[uU][0-9A-Fa-f]{4}(?:\\[uU][0-9A-Fa-f]{4})*)|[0-7]{1,3}|.)', one, text, flags=re.S) if '\\' in text else text


def parse(text):
    tokens = [(quoted, mark, word) for quoted, mark, word in TOKEN.findall(text) if quoted or mark or word]
    at = 0

    def expect(mark):
        nonlocal at
        if tokens[at][1] != mark:
            raise NotAProject('%r expected, not %r' % (mark, ''.join(tokens[at])))
        at += 1

    def value():
        nonlocal at
        quoted, mark, word = tokens[at]
        at += 1
        if quoted:
            return unescape(quoted[1:-1])
        if word:
            return word
        if mark == '{':
            found = {}
            while tokens[at][1] != '}':
                key = value()
                expect('=')
                found[key] = value()
                expect(';')
            at += 1
            return found
        if mark == '(':
            found = []
            while tokens[at][1] != ')':
                found.append(value())
                if tokens[at][1] == ',':
                    at += 1
            at += 1
            return found
        raise NotAProject('%r in a place where a value belongs' % mark)
    return value()


class Project:
    def __init__(self, xcodeproj):
        self.path = os.path.abspath(xcodeproj)
        self.dir, self.file = os.path.dirname(self.path), os.path.join(self.path, 'project.pbxproj')
        if not os.path.isfile(self.file):
            if os.path.isfile(os.path.join(self.path, 'project.xcproj')):
                raise NotAProject('%s is in the newer format of Xcode 27 (project.xcproj), which these tools do not read yet. Xcode writes the older one with '
                                  '"xcodebuild -convert-project"' % self.path)
            raise NotAProject('%s holds no project.pbxproj' % self.path)
        with open(self.file, encoding='utf-8', errors='replace') as stream:
            text = stream.read()
        try:
            document = parse(text)
            self.o, self.id = document['objects'], document['rootObject']
            self.root = self.o[self.id]
        except (IndexError, KeyError, TypeError, NotAProject) as error:
            raise NotAProject('%s is no Xcode project: %s' % (self.file, error or 'it is cut off')) from error
        self.folder = os.path.normpath(os.path.join(self.dir, self.root.get('projectDirPath') or ''))
        self.parent = {child: one for one, value in self.o.items() for child in value.get('children') or []}

    def path_of(self, reference):
        """Where a file or a group lies on the disk"""
        parts = []
        while reference:
            one = self.o.get(reference, {})
            tree = one.get('sourceTree', '<group>')
            parts += [one['path']] if one.get('path') else []
            if tree == '<absolute>':
                return os.path.normpath(os.path.join('/', *reversed(parts)))
            if tree != '<group>':
                break
            reference = self.parent.get(reference)
        return os.path.normpath(os.path.join(self.folder, *reversed(parts)))

    def targets(self):
        """(identifier, name, product type, kind) of every target"""
        return [(one, self.o[one].get('name'), self.o[one].get('productType'), self.o[one].get('isa')) for one in self.root.get('targets', []) if one in self.o]


def on_disk(path):
    """PATH, or the one path that differs from it only in upper and lower case, as a Mac's disk finds it. None when there is none, or several."""
    if os.path.exists(path):
        return path
    found = os.sep
    for part in os.path.abspath(path).split(os.sep)[1:]:
        if os.path.exists(os.path.join(found, part)):
            found = os.path.join(found, part)
            continue
        try:
            alike = [one for one in os.listdir(found) if one.lower() == part.lower()]
        except OSError:
            return None
        if len(alike) != 1:
            return None
        found = os.path.join(found, alike[0])
    return found
