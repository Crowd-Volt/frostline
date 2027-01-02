"""Reads project.pbxproj, the file in which an .xcodeproj keeps its project: an old property list of objects that name each other by identifier.
A project in the newer format of Xcode 27 (xcproj.py) comes out as the same objects."""
import contextlib
import io
import json
import os
import re
import sys
import unicodedata

import xcproj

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


def written(value, depth=0):
    """What parse() gives as VALUE, as a project.pbxproj has it"""
    pad = '\t' * depth
    if isinstance(value, dict):
        return '{\n%s%s}' % (''.join('%s\t%s = %s;\n' % (pad, written(key), written(one, depth + 1)) for key, one in value.items()), pad)
    if isinstance(value, list):
        return '(\n%s%s)' % (''.join('%s\t%s,\n' % (pad, written(one, depth + 1)) for one in value), pad)
    return value if re.fullmatch(r'(?!.*//)[A-Za-z0-9_./]+', value) else json.dumps(value, ensure_ascii=False)


# where a copy phase copies to, by the name in Xcode 27 and by the number before it
SUBFOLDERS = {'None': '0', 'Wrapper': '1', 'Executables': '6', 'Resources': '7', 'Frameworks': '10', 'SharedFrameworks': '11', 'SharedSupport': '12', 'PlugIns': '13', 'Java': '15', 'Product': '16'}


def older(path):
    """The text of a project.pbxproj for the project.xcproj at PATH, as Xcode 16 wrote it: CocoaPods 1.16.2 does not read what Xcode 27 writes. A word of it that is not
    known here is a mistake: it would be gone."""
    said = io.StringIO()
    with open(path, encoding='utf-8') as stream, contextlib.redirect_stderr(said):
        document = convert(stream.read())
    if said.getvalue():
        raise NotAProject(said.getvalue().strip().removeprefix('warning: '))
    document['objectVersion'] = document['objects'][document['rootObject']]['preferredProjectObjectVersion'] = '77'
    for one in document['objects'].values():
        if 'dstSubfolder' in one:
            place = one.pop('dstSubfolder')
            if place not in SUBFOLDERS:
                raise NotAProject('the older format has no copy phase that copies to %s' % place)
            one['dstSubfolderSpec'] = SUBFOLDERS[place]
    document['objects'] = dict(sorted(document['objects'].items(), key=lambda one: (one[1]['isa'], one[0])))
    text = '// !$*UTF8*$!\n%s\n' % written(document)
    if parse(text) != document:
        raise NotAProject('it cannot be written in the older format')
    return text


def convert(text):
    try:
        return xcproj.convert(text)
    except ValueError as error:
        raise NotAProject(error) from error


class Project:
    def __init__(self, xcodeproj):
        self.path = os.path.abspath(xcodeproj)
        self.dir = os.path.dirname(self.path)
        there = [name for name in ('project.pbxproj', xcproj.FILE) if os.path.isfile(os.path.join(self.path, name))]
        if not there:
            raise NotAProject('%s holds no project.pbxproj' % self.path)
        if len(there) > 1:
            print('warning: %s holds %s; the first one is read' % (self.path, ' and '.join(there)), file=sys.stderr)
        self.file = os.path.join(self.path, there[0])
        with open(self.file, encoding='utf-8', errors='replace') as stream:
            text = stream.read()
        try:
            document = convert(text) if there[0] == xcproj.FILE else parse(text)
            self.o, self.id = document['objects'], document['rootObject']
            self.root = self.o[self.id]
        except (IndexError, KeyError, TypeError, NotAProject) as error:
            raise NotAProject('%s is no Xcode project: %s' % (self.file, error or 'it is cut off')) from error
        self.folder = os.path.normpath(os.path.join(self.dir, self.root.get('projectDirPath') or ''))
        self.parent = {}
        for one in dict.fromkeys([*self.groups(), *self.o]):
            for child in self.o[one].get('children') or []:
                self.parent.setdefault(child, one)

    def groups(self):
        """The groups in the order of Xcode's list, from the main one down. A file can stand in several of them, after a merge for instance: Xcode keeps it in one and says so."""
        found, waiting = {}, [self.root.get('mainGroup')]
        while waiting:
            one = waiting.pop()
            if one in self.o and one not in found:
                found[one] = True
                waiting += reversed(self.o[one].get('children') or [])
        return found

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
    """PATH, or the one path that differs from it only in upper and lower case or in how an accent is written (one character, or a letter and an accent of its own), as a Mac's
    disk finds it. None when there is none, or several."""
    def same(name): return unicodedata.normalize('NFD', name).lower()
    if os.path.exists(path):
        return path
    found = os.sep
    for part in os.path.abspath(path).split(os.sep)[1:]:
        if os.path.exists(os.path.join(found, part)):
            found = os.path.join(found, part)
            continue
        try:
            alike = [one for one in os.listdir(found) if same(one) == same(part)]
        except OSError:
            return None
        if len(alike) != 1:
            return None
        found = os.path.join(found, alike[0])
    return found
