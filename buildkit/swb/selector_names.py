"""The selectors of a static library that no command names, only an object file: one more object for the linker that holds them.

Code compiled by Apple's clang calls `_objc_msgSend$SELECTOR`, and the linker makes that stub and the selector's name. ld64.lld up to 23.1 writes
the names down before it loads the libraries that object files ask for by themselves (LC_LINKER_OPTION: `import X`, `@import X`). Names that only
such a library uses are missing then: lld crashes, ends with "rebase target address ... does not fit into chained fixup", or makes stubs that
send another selector. LLVM's main has the order right (prepareObjCStubs after resolveLCLinkerOptions); with a release that has it this file goes:
its use is then taken out of bin/ld64. Naming the library on the command instead would load more of it: -ObjC and -all_load do not count for a
library that an object asks for. Names, not references to the stubs: for a reference lld makes a stub, needed or not, and a stub needs _objc_msgSend."""
import mmap
import os
import re
import struct

CPU = {'arm64': 0x100000c}      # lld makes these stubs for no other processor of an iPhone or its simulator
OBJECT, ARCHIVE, FAT = b'\xcf\xfa\xed\xfe', b'!<arch>\n', (b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf')
STUB = re.compile(rb'_objc_msgSend\$[^\0]+(?=\0)')
FRAMEWORK = ('-framework', '-weak_framework', '-needed_framework', '-reexport_framework')
LIBRARY = re.compile(r'-(?:weak-|needed-|reexport-|hidden-)?l([^/]+)$')


def content(path):
    """The bytes of a file, not read before they are looked at; none for what is no file or empty."""
    try:
        with open(path, 'rb') as file:
            return mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ)
    except (OSError, ValueError):
        return b''


def slices(data, cpu):
    """(begin, end) of what DATA holds for this processor: all of it, or that part of a universal file."""
    if data[:4] not in FAT:
        return [(0, len(data))]
    wide, found = data[:4] == FAT[1], []
    for k in range(min(struct.unpack_from('>I', data, 4)[0], 16)):
        entry = 8 + k * (32 if wide else 20)
        if struct.unpack_from('>I', data, entry)[0] == cpu:
            offset, size = struct.unpack_from('>QQ' if wide else '>II', data, entry + 8)
            found.append((offset, offset + size))
    return found


def is_object(data, cpu, start):
    return data[start:start + 4] == OBJECT and struct.unpack_from('<I', data, start + 4)[0] == cpu and struct.unpack_from('<I', data, start + 12)[0] == 1


def is_static(data, cpu):
    """A static library, or a framework whose binary is one object file."""
    return any(data[start:start + 8] == ARCHIVE or is_object(data, cpu, start) for start, _ in slices(data, cpu))


def objects(data, cpu):
    """Where the object files for this processor begin in DATA: an object, a static library or a universal file of these."""
    for start, end in slices(data, cpu):
        if is_object(data, cpu, start):
            yield start
        elif data[start:start + 8] == ARCHIVE:
            at = start + 8
            while at + 60 <= end and data[at + 58:at + 60] == b'`\n':
                name, size = data[at:at + 16], int(data[at + 48:at + 58])
                if size < 0:
                    return
                member = at + 60 + (int(name[3:]) if name.startswith(b'#1/') else 0)
                if is_object(data, cpu, member):
                    yield member
                at += 60 + size + (size & 1)


def asked(data, cpu):
    """What the object files in DATA ask the linker for: {('-framework', NAME), ('-l', NAME)}. A file that is cut off or wrong is the linker's to
    tell about."""
    found = set()
    try:
        for start in objects(data, cpu):
            at = start + 32
            for _ in range(struct.unpack_from('<I', data, start + 16)[0]):
                command, size = struct.unpack_from('<II', data, at)
                if size < 8:
                    break
                if command == 0x2d:
                    words = data[at + 12:at + size].split(b'\0')
                    if words[0] == b'-framework':
                        found.add(('-framework', os.fsdecode(words[1])))
                    elif words[0].startswith(b'-l'):
                        found.add(('-l', os.fsdecode(words[0][2:])))
                at += size
    except (struct.error, ValueError, IndexError):
        pass
    return found


class Libraries:
    """What `-framework NAME` and `-lNAME` stand for in a link, as lld looks for it: the first folder that has it. The SDK's folders have no
    static library."""
    def __init__(self, args):
        value = lambda flag: next((args[k + 1] for k, a in enumerate(args[:-1]) if a == flag), None)
        sdk, self.folders = value('-syslibroot'), {'-F': [], '-L': []}
        for k, a in enumerate(args):
            if a[:2] in self.folders:
                folder = a[2:] or (args[k + 1] if k + 1 < len(args) else '')
                if folder and not (sdk and (folder + '/').startswith(sdk.rstrip('/') + '/')) and folder not in self.folders[a[:2]]:
                    self.folders[a[:2]].append(folder)

    def find(self, kind, name):
        for folder in self.folders['-F' if kind == '-framework' else '-L']:
            for path in ([os.path.join(folder, name + '.framework', name)] if kind == '-framework' else
                         [os.path.join(folder, 'lib' + name + ending) for ending in ('.tbd', '.dylib', '.a')]):
                if os.path.exists(path):
                    return path
        return None

    def static(self, cpu, but):
        """The static libraries in these folders, without those named in BUT. The compiler's own folder (libswiftCxx.a), which is in every link, has
        none that sends anything or needs a library of the app."""
        found = set()
        for flag, kind, shape in ('-F', '-framework', re.compile(r'(.+)\.framework$')), ('-L', '-l', re.compile(r'lib(.+)\.a$')):
            for folder in self.folders[flag]:
                try:
                    names = [m[1] for m in map(shape.match, os.listdir(folder)) if m]
                except OSError:
                    continue
                for name in names if 'swiftCxx' not in names else ():
                    path = (kind, name) not in but and self.find(kind, name)
                    if path and path not in found:
                        data = content(path)
                        try:
                            if is_static(data, cpu):
                                found.add(path)
                        except struct.error:
                            pass
        return found


def inputs(args):
    """The libraries that this link names, as {('-framework', NAME), ('-l', NAME)}, and its other words that can be files"""
    named, files = set(), []
    for k, a in enumerate(args):
        if a in FRAMEWORK and k + 1 < len(args):
            named.add(('-framework', args[k + 1]))
        elif LIBRARY.match(a):
            named.add(('-l', LIBRARY.match(a)[1]))
        elif a == '-filelist' and k + 1 < len(args):
            listed, _, folder = args[k + 1].partition(',')
            try:
                with open(listed) as file:
                    files += [os.path.join(folder, line.strip()) for line in file if line.strip()]
            except OSError:
                pass
        elif not a.startswith('-'):
            files.append(a)
    return named, files


def unknown_to_lld(args):
    """The names of the stubs that lld may meet too late in this final link: those in the static libraries that it loads only because an object file
    asks for them, and, when there is such a one, those in the libraries of the command, of which it may be the first to need a member."""
    cpu = CPU.get(next((args[k + 1] for k, a in enumerate(args[:-1]) if a == '-arch'), None))
    if not cpu:
        return []
    libraries, (named, files) = Libraries(args), inputs(args)
    late = libraries.static(cpu, named).difference(files)
    if not late:        # most links: no object file is read
        return []
    known = set(filter(None, (libraries.find(*library) for library in named))) | set(files)
    in_time, queue, names, seen = list(known), list(known), set(), set(named)
    while queue:
        for library in asked(content(queue.pop()), cpu) - seen:
            seen.add(library)
            path = libraries.find(*library)
            if path and path not in known:
                known.add(path)
                queue.append(path)
                if path in late:
                    names.update(STUB.findall(content(path)))
    if known & late:
        for path in in_time:
            data = content(path)
            try:
                if any(data[start:start + 8] == ARCHIVE for start, _ in slices(data, cpu)):
                    names.update(STUB.findall(data))
            except struct.error:
                pass
    return sorted(names)


def object_file(names, cpu=CPU['arm64']):
    """An object file that holds the selectors of NAMES where the linker looks for them, each kept by a symbol of its own."""
    text, table, symbols = bytearray(), bytearray(b'\0'), bytearray()
    for k, name in enumerate(names):
        symbols += struct.pack('<IBBHQ', len(table), 0xe, 1, 0x20, len(text))       # in the first section, not to be stripped
        table += b'l_fl%d\0' % k
        text += name.partition(b'$')[2] + b'\0'
    size = len(text)
    text += b'\0' * (-size % 8)
    table += b'\0' * (-len(table) % 8)
    commands = 72 + 80 + 24
    at = 32 + commands
    end = at + len(text)
    return (struct.pack('<4sIIIIIII', OBJECT, cpu, 0, 1, 2, commands, 0x2000, 0)
            + struct.pack('<II16sQQQQIIII', 0x19, 72 + 80, b'', 0, size, at, size, 7, 7, 1, 0)
            + struct.pack('<16s16sQQIIIIIIII', b'__objc_methname', b'__TEXT', 0, size, at, 0, 0, 0, 2, 0, 0, 0)
            + struct.pack('<IIIIII', 2, 24, end, len(names), end + len(symbols), len(table)) + bytes(text) + bytes(symbols) + bytes(table))


def write(names, path):
    """PATH with an object that holds NAMES. One that is right already stays: it is an input of the link."""
    text = object_file(names)
    if content(path)[:] == text:
        return
    temporary = '%s.%d' % (path, os.getpid())
    with open(temporary, 'wb') as file:
        file.write(text)
    os.replace(temporary, path)
