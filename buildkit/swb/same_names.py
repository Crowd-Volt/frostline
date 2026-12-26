"""Two libraries that define the same names, as when each has a copy of one C file: Apple's linker links them under -dead_strip, and ld64.lld stops.

What Apple's does stands in the source of ld64 (957.1: Resolver::doAtom, SymbolTable::addByName and checkDuplicateSymbols). A member of a static library is loaded because
something asks for one of its names. When it brings another definition of a name that the program has already, one of the two stays, all callers get it, the other falls away, and
a warning names both. Three cases are errors: a link without -dead_strip; two definitions that are in the link whether something asks for them or not
(object files, -force_load, -all_load, and Objective-C and Swift under -ObjC), when the name is used; and absolute symbols.

Which one stays is not the same everywhere. In that source it is the one that stands LAST on the command (pickLowerOrdinal takes the higher number). The linker of Xcode 15 and
later has no public source. Of a program that it made we know that it kept the definition of a -force_load library, which clang puts first on the command, and not the one of
the library after it. So here the first one stays. For two libraries that both wait to be asked, nobody has looked what Xcode's linker takes; the warning is for that.

lld can do the same when the other definition is a weak one. So a link that failed for such names is made again with a copy of the library where they are weak. That is written
down beside the link's own files, and its next runs begin with the copies: a link pays for the failed one once. A link without such names pays nothing. What is not certain to
come out as with Apple's linker stays lld's error."""
import functools
import hashlib
import json
import os
import re
import struct
from pathlib import Path

from selector_names import ARCHIVE, CPU, FRAMEWORK, LIBRARY, Libraries, content, is_object, slices

ERROR = re.compile(r'^\S*ld64\.lld: error: (?!too many errors emitted)(.*)$', re.M)
TWICE = re.compile(r'^\S*ld64\.lld: error: duplicate symbol: (.+)\n>>> defined in (.+)(?:\n>>> {2,}(.+))?\n>>> defined in (.+)(?:\n>>> {2,}(.+))?$', re.M)
LOADED = re.compile(r'^.* forced load of (.*)\n?', re.M)                # what -why_load says of each member of a library
EXTERNAL, DEFINED, STAB, WEAK, ALTERNATIVE, SUBSECTIONS = 1, 0xe, 0xe0, 0x80, 0x200, 0x2000
# `ld:` in front, by which the engine knows a linker's words for a person
WARNING = ("ld: warning: the same name is defined in two places: %s and %s both have %s. The program has the first one%s. If the two are not the same "
           "code, whoever calls the second one gets the wrong one")
OBJC = (b'_OBJC_CLASS_$_', b'_OBJC_METACLASS_$_', b'_OBJC_EHTYPE_$_', b'_OBJC_IVAR_$_')


def members(data, cpu):
    """(name, where it begins) of the objects for this processor in a static library or an object file. Where counts from the beginning of the file."""
    for start, end in slices(data, cpu)[:1]:
        if data[start:start + 8] != ARCHIVE:
            yield '', start
            continue
        at, names = start + 8, b''
        while at + 60 <= end and data[at + 58:at + 60] == b'`\n':
            name, size, body = data[at:at + 16].rstrip(), int(data[at + 48:at + 58]), at + 60
            if name == b'//':
                names = data[body:body + size]
            elif name.startswith(b'#1/'):
                name, body = data[body:body + int(name[3:])].rstrip(b'\0'), body + int(name[3:])
            elif re.fullmatch(rb'/\d+', name):
                name = names[int(name[1:]):].split(b'\n', 1)[0]
            if is_object(data, cpu, body):
                yield os.path.basename(os.fsdecode(name.rstrip(b'/'))), body
            at += 60 + size + (size & 1)


class Member:
    """The object at START in DATA: the names that others can use, and where their entries stand"""
    def __init__(self, data, start):
        self.strong, self.objc, self.places = {}, False, {}
        self.divided = bool(struct.unpack_from('<I', data, start + 24)[0] & SUBSECTIONS)
        at, table = start + 32, None
        for _ in range(struct.unpack_from('<I', data, start + 16)[0]):
            command, size = struct.unpack_from('<II', data, at)
            if command == 0x19:                                         # a segment with its sections
                for place in range(at + 72, at + 72 + 80 * struct.unpack_from('<I', data, at + 64)[0], 80):
                    section, segment = data[place:place + 16].rstrip(b'\0'), data[place + 16:place + 32].rstrip(b'\0')
                    self.objc |= section == b'__objc_catlist' or segment == b'__TEXT' and section.startswith(b'__swift')       # as in ld64's hasObjC2Categories, and in lld
            elif command == 2:
                table = struct.unpack_from('<IIII', data, at + 8)
            at += size
        for k in range(table[1] if table else 0):
            entry = start + table[0] + 16 * k
            index, kind, section, about, value = struct.unpack_from('<IBBHQ', data, entry)
            if kind & STAB or kind & DEFINED != DEFINED:
                continue
            begins = start + table[2] + index
            name = data[begins:data.find(b'\0', begins)]
            self.places.setdefault(section, {}).setdefault(value, []).append((name, kind & EXTERNAL, about))
            self.objc |= name.startswith(OBJC[0])
            if kind & EXTERNAL and not about & WEAK:
                self.strong[name] = (entry + 6, about)

    def can_lose(self, names):
        """Whether NAMES can fall away here without another name: none of them is a class of Objective-C, which the list of classes names too, and each begins a part of its
        own that no other name for others lies in."""
        if not self.divided or any(name.startswith(OBJC) for name in names):
            return False
        for places in self.places.values():
            falls = False
            for value in sorted(places):
                here = [one for one in places[value] if one[1]]
                if any(about & ALTERNATIVE for _, _, about in places[value]):
                    if falls or any(name in names for name, _, _ in here):
                        return False
                    continue
                falls = any(name in names for name, _, _ in here)
                if falls and any(name not in names for name, _, _ in here):
                    return False
        return True


class Command:
    """The inputs of the link WORDS, in their order"""
    def __init__(self, words):
        self.words, self.libraries, self.places, self.forced, self.whole = words, Libraries(words), {}, set(), '-all_load' in words
        self.cpu, self.objc = CPU.get(next((words[k + 1] for k, word in enumerate(words[:-1]) if word == '-arch'), None)), '-ObjC' in words
        for word, following in zip(words, [*words[1:], '']):
            if word in FRAMEWORK:
                self.add(self.libraries.find('-framework', following))
            elif LIBRARY.match(word):
                self.add(self.libraries.find('-l', LIBRARY.match(word)[1]))
            elif word == '-filelist':
                for one in self.listed(following):
                    self.add(one)
            elif not word.startswith('-'):
                self.add(word)
            if word == '-force_load':
                self.forced.add(os.path.realpath(following))

    @staticmethod
    def listed(value):
        name, _, folder = value.partition(',')
        try:
            return [os.path.join(folder, line.strip()) for line in Path(name).read_text().splitlines() if line.strip()]
        except OSError:
            return []

    def add(self, path):
        if path:
            self.places.setdefault(os.path.realpath(path), len(self.places))

    def place(self, one):
        """What comes first of two definitions. A library that only an object asks for comes after the command."""
        return self.places.get(os.path.realpath(one[0]), len(self.places)), list(objects(one[0], self.cpu)).index(one[1:])

    def named(self, one):
        return os.path.realpath(one[0]) in self.places

    def in_any_case(self, one, member):
        """Whether the object is in the link without being asked for"""
        path = os.path.realpath(one[0])
        return not one[1] or path in self.forced or path in self.places and (self.whole or self.objc and member.objc)

    def with_copies(self, copies, folder):
        """The words with COPIES, {a library or an object: the copy that is taken for it}. One that the linker finds by its name lies in a folder that is searched first."""
        words, files = list(self.words), {os.path.realpath(path): copy for path, copy in copies.items()}
        for k, word in enumerate(self.words):
            before = self.words[k - 1] if k else ''
            if before == '-filelist':
                listed = self.listed(word)
                if any(os.path.realpath(one) in files for one in listed):
                    words[k] = os.path.join(folder, 'inputs-%d' % k)
                    Path(words[k]).write_text(''.join(files.get(os.path.realpath(one), one) + '\n' for one in listed))
            elif not word.startswith('-') and before != '-o':
                words[k] = files.get(os.path.realpath(word), word)
        return [*(part for option in ('-L', '-F') if os.path.isdir(os.path.join(folder, option[1])) for part in (option, os.path.join(folder, option[1]))), *words]

    def copy_of(self, path, folder):
        """Where the copy of PATH goes"""
        name = os.path.basename(path)
        library, own = re.fullmatch(r'lib(.+)\.a', name), os.path.realpath(path)
        if library and os.path.realpath(self.libraries.find('-l', library[1]) or '') == own:
            return os.path.join(folder, 'L', name)
        if path.endswith('%s.framework/%s' % (name, name)) and os.path.realpath(self.libraries.find('-framework', name) or '') == own:
            return os.path.join(folder, 'F', name + '.framework', name)
        return os.path.join(folder, hashlib.sha256(os.fsencode(own)).hexdigest()[:16], name)


@functools.cache                        # one link looks at the same few files several times
def objects(path, cpu):
    """{(name of the member, how many of that name stand before it): where it begins}"""
    found, counted = {}, {}
    for name, start in members(content(path), cpu):
        found[name, counted.setdefault(name, 0)] = start
        counted[name] += 1
    return found


def named(text):
    """(file, member) that lld's TEXT stands for: `FILE` or `FILE(MEMBER)`"""
    if os.path.isfile(text):
        return text, ''
    for cut in re.finditer(r'\(', text):
        if text.endswith(')') and os.path.isfile(text[:cut.start()]):
            return text[:cut.start()], text[cut.end():-1]
    return None


class Twice:
    """The definitions that fall away in one link. Each is (what stays, what falls away, a name that both have), where the first two are (file, member, how many of that name
    stand before it)."""
    def __init__(self, words, beside):
        self.command, self.folder, self.record = Command(words), beside + '.same-names', Path(beside + '.same-names.json')
        try:
            kept = json.loads(self.record.read_text())
            self.pairs, self.stamps = [(tuple(a), tuple(b), name) for a, b, name in kept['pairs']], kept['copies']
        except (OSError, ValueError, KeyError, TypeError):
            self.pairs, self.stamps = [], {}
        self.kept, self.originals, self.warnings = json.dumps([self.pairs, self.stamps]), {}, []

    @functools.cache
    def member(self, one):
        at = objects(one[0], self.command.cpu).get(one[1:])
        return Member(content(one[0]), at) if at is not None else None

    def words(self):
        """The link's words with the copies. A pair that this link cannot have any more is forgotten."""
        weak, pairs, said, self.originals = {}, [], {}, {}
        for one, two, name in self.pairs:
            found = self.stays_and_falls([one, two])
            if found:
                (first, other), both, marks = found
                pairs.append((first, other, name))
                weak.setdefault(other[0], {}).update(marks)
                said.setdefault((first[0], other[0]), []).append((first, other, name, both))
        self.warnings = []
        for found in said.values():                                     # one for two libraries, however many objects both have
            first, other, name, _ = found[0]
            count = sum(both for *_, both in found)
            texts = [os.path.basename(one[0]) if len(found) > 1 else label(one) for one in (first, other)]
            self.warnings.append(WARNING % (*texts, name if count == 1 else '%s and %d more' % (name, count - 1),
                                            ", as with Apple's linker" if self.command.in_any_case(first, self.member(first)) else "; Xcode's linker may take the other"))
        self.pairs, copies = pairs, {}
        for path, marks in weak.items():
            copies[path] = copy = self.command.copy_of(path, self.folder)
            self.originals[copy] = path
            state = os.stat(path)
            stamp = [path, state.st_size, state.st_mtime_ns, state.st_ctime_ns, state.st_ino, sorted(marks.items())]      # an unpacked library can have the time that its author gave it
            if json.dumps(self.stamps.get(copy)) != json.dumps(stamp) or not os.path.exists(copy):
                weakened(path, copy, marks, self.command.cpu)
                self.stamps[copy] = stamp
        self.stamps = {copy: stamp for copy, stamp in self.stamps.items() if copy in self.originals}
        for at, _, files in os.walk(self.folder):                       # an old copy would be found by its name
            for old in {os.path.join(at, name) for name in files} - self.originals.keys():
                os.unlink(old)
        return self.command.with_copies(copies, self.folder) if copies else list(self.command.words)

    def stays_and_falls(self, pair):
        """((the one of PAIR that stays, the one that falls away), how many names both have, {where the entry of such a name stands: what it says}), or None when Apple's linker
        would not take the two, or it is not sure that lld would make the same of them"""
        if not all(self.member(one) and (one[1] or self.command.named(one)) for one in pair):
            return None
        first, other = sorted(pair, key=self.command.place)
        stays, falls = self.member(first), self.member(other)
        both = stays.strong.keys() & falls.strong.keys()
        if not both or not falls.can_lose(both) or self.command.in_any_case(first, stays) and self.command.in_any_case(other, falls):
            return None
        return (first, other), len(both), dict(falls.strong[one] for one in both)

    def learn(self, said):
        """Whether all errors in SAID are names that Apple's linker takes, and at least one is new"""
        found, groups = TWICE.findall(said), {}
        if not found or len(found) != len(ERROR.findall(said)):
            return False
        for name, a, a_file, b, b_file in found:
            groups.setdefault(name, []).extend([a_file or a, b_file or b])
        new = []
        for name, texts in groups.items():
            both, same = [named(text) for text in dict.fromkeys(texts)], len(set(texts)) == 1
            if None in both:
                return False
            here = [[(path, *key) for key in objects(path, self.command.cpu) if key[0] == member] for path, member in both]
            if same and len(here[0]) == 2:                              # two members of one library that have one name
                here = [[one] for one in here[0]]
            if any(len(one) != 1 for one in here) or len(here) < 2:
                return False
            here = sorted((one for one, in here), key=self.command.place)
            if sum(self.command.in_any_case(one, self.member(one)) for one in here) > 1:
                return False
            for other in here[1:]:
                if not self.stays_and_falls([here[0], other]):
                    return False
                if {here[0], other} not in [set(pair[:2]) for pair in (*self.pairs, *new)]:
                    new.append((here[0], other, name))
        self.pairs += new
        return bool(new)

    def not_loaded(self, said):
        """Forget the pairs of which one was not loaded this time, as SAID has it: the other one is not to be weak then. Returns whether there was one."""
        loaded = {self.original(one) for one in LOADED.findall(said)}
        there = [pair for pair in self.pairs if all(not one[1] or '%s(%s)' % one[:2] in loaded for one in pair[:2])]
        gone, self.pairs = len(there) < len(self.pairs), there
        return gone

    def original(self, text):
        for copy, path in self.originals.items():
            text = text.replace(copy, path)
        return text

    def inputs(self, words):
        """The file that says what the link read, for the build that asks when to link again: it names the libraries themselves and not the copies"""
        path = next((words[k + 1] for k, word in enumerate(words[:-1]) if word == '-dependency_info'), None)
        if not path or not self.originals or not os.path.isfile(path):
            return
        data = Path(path).read_bytes()                                  # each entry is a byte that says what it is, a path and a zero
        for copy, original in self.originals.items():
            data = data.replace(b'\x10%s\0' % os.fsencode(copy), b'\x10%s\0' % os.fsencode(original))
        Path(path).write_bytes(re.sub(rb'(?s)(?<=\0).%s[^\0]*\0' % re.escape(os.fsencode(self.folder + os.sep)), b'', data))

    def keep(self):
        if json.dumps([self.pairs, self.stamps]) == self.kept:
            return
        if self.pairs:
            self.record.write_text(json.dumps({'pairs': self.pairs, 'copies': self.stamps}))
        else:
            self.record.unlink(missing_ok=True)


def label(one):
    return os.path.basename(one[0]) + ('(%s)' % one[1] if one[1] else '')


def weakened(path, copy, marks, cpu):
    """Write the part of PATH for this processor to COPY, with MARKS, {place in PATH: what the entry says about a name}, as weak definitions"""
    data = content(path)
    start, end = next(iter(slices(data, cpu)))
    os.makedirs(os.path.dirname(copy), exist_ok=True)
    temporary = '%s.%d' % (copy, os.getpid())
    with open(temporary, 'wb') as out:
        for at in range(start, end, 1 << 24):
            out.write(data[at:min(at + (1 << 24), end)])
        for place, about in marks.items():
            out.seek(place - start)
            out.write(struct.pack('<H', about | WEAK))
    os.replace(temporary, copy)


def link(words, beside, lld):
    """The link WORDS by LLD(words), which returns its status and what it wrote to its output and to its errors. BESIDE begins the names of the link's own files."""
    if '-dead_strip' not in words:
        return lld(words)
    twice = Twice(words, beside) if os.path.exists(beside + '.same-names.json') else None
    for number in range(20):
        now = twice.words() if twice else words
        copies = bool(twice and twice.originals)
        all_errors = ['--error-limit=0'] * (number > 0)                 # else lld says twenty in a round, and two copies of a large library have hundreds of names
        status, out, errors = lld([*now, '--dead-strip-duplicates', *all_errors, *['-why_load'] * (copies and '-why_load' not in words)])
        if copies:
            out, errors = twice.original(out), twice.original(errors)
            if not status and twice.not_loaded(out):
                continue
            out = out if '-why_load' in words else LOADED.sub('', out)
        if not status or not TWICE.search(errors):
            break
        twice = twice or Twice(words, beside)
        if not twice.learn(errors):
            break
    if twice and not status:
        twice.keep()
        twice.inputs(words)
        errors += ''.join(one + '\n' for one in twice.warnings)
    return status, out, errors
