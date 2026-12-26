#!/usr/bin/env python3
"""xip_sdk.py XCODE.xip FOLDER [iPhoneSimulator] [iPhoneOS]: take the iOS simulator SDK and the files that
tests need out of an Xcode download, or the SDK of an iPhone, or both, and nothing else.

You fetch the .xip from Apple yourself. This program reads it on this machine and contacts nobody. It writes FOLDER/iPhoneSimulator.sdk and
beside it FOLDER/tests (XCTest and Swift Testing), FOLDER/iPhoneOS.sdk, and FOLDER/from.json (which Xcode they are of, by the SDKs' own files).
What is there already is replaced only when all that is new is complete.

A .xip is a XAR archive (a header, a compressed table of contents in XML, then the data) with one large member, Content: a "pbzx" stream,
which is a row of XZ chunks, and in it a cpio archive in the old portable form ("odc"). All three are read here from their descriptions.

What is checked: every size before it is used, the checksum of the table of contents and the one it names for Content. That finds a damaged
download. It is NOT a check of Apple's signature: take the file from Apple's own site only. Names that are absolute or hold "..", links that
leave the SDK, devices and files that are there twice stop the program; links are made last, so nothing is ever written through one."""
import collections
import concurrent.futures
import hashlib
import json
import lzma
import os
import re
import shutil
import stat
import struct
import sys
import tempfile
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

SDK = 'Contents/Developer/Platforms/%s.platform/Developer/SDKs/%s.sdk/'
TOP = 'Contents/Developer/Platforms/iPhoneSimulator.platform/Developer/'
TESTS = {TOP + 'Library/': 'tests/Library/', TOP + 'usr/': 'tests/usr/'}
NAMES = {'iPhoneSimulator': ('iphonesimulator', 'iOS simulator SDK'), 'iPhoneOS': ('iphoneos', "SDK for an iPhone")}
APP = re.compile(r'Xcode[A-Za-z0-9_.+-]*\.app')
SUMS = ('sha1', 'sha256', 'sha512')
MAX_TOC, MAX_CHUNK, MAX_FILES, MAX_BYTES = 16 << 20, 64 << 20, 300_000, 12 << 30


class Refused(ValueError):
    pass


def exact(read, size, what):
    data = read(size)
    if len(data) != size:
        raise Refused('the file ends inside %s: is the download complete?' % what)
    return data


def content(f):
    """(offset, size, checksum name, checksum) of the member Content in the XAR archive F."""
    head = exact(f.read, 28, 'its header')
    if head[:4] != b'xar!':
        raise Refused('this is not a .xip')
    size, _, packed, unpacked, _ = struct.unpack('>HHQQI', head[4:28])
    if not 28 <= size <= 4096 or not 0 < packed <= MAX_TOC or not 0 < unpacked <= MAX_TOC:
        raise Refused('the table of contents has a size that cannot be')
    exact(f.read, size - 28, 'its header')
    table = exact(f.read, packed, 'its table of contents')
    text = zlib.decompressobj().decompress(table, MAX_TOC)
    if len(text) != unpacked or b'<!DOCTYPE' in text or b'<!ENTITY' in text:
        raise Refused('the table of contents is damaged')
    toc, heap = ET.fromstring(text).find('toc'), size + packed
    try:
        own = toc.find('checksum')
        name = own.get('style', '').lower()
        f.seek(heap + int(own.findtext('offset')))
        if name not in SUMS or f.read(int(own.findtext('size'))) != hashlib.new(name, table).digest():
            raise Refused('the table of contents does not match its checksum: is the download complete?')
        data = next(one for one in toc.findall('file') if one.findtext('name') == 'Content').find('data')
        archived = data.find('archived-checksum')
        found = heap + int(data.findtext('offset')), int(data.findtext('size')), archived.get('style', '').lower(), archived.text.strip().lower()
    except (AttributeError, StopIteration, TypeError):
        raise Refused('the table of contents names no Content')
    if found[2] not in SUMS or found[0] < heap or found[1] < 0:
        raise Refused('the table of contents names no usable checksum for Content')
    return found


def unpacked(index, size, stored):
    if len(stored) == size:
        return stored
    packed = lzma.LZMADecompressor(lzma.FORMAT_XZ)
    data = packed.decompress(stored, size + 1)
    if len(data) != size or not packed.eof:
        raise Refused('chunk %d has another size than it says' % index)
    return data


def chunks(f, size, seen, workers=min(8, os.cpu_count() or 1)):
    """The unpacked chunks of the pbzx stream of SIZE bytes at F, in order; SEEN is told every stored byte."""
    def read(count, what):
        nonlocal size
        if count > size:
            raise Refused('%s is larger than the archive' % what)
        size -= count
        data = exact(f.read, count, what)
        seen(data)
        return data
    if read(4, 'the stream') != b'pbzx':
        raise Refused('Content is not a pbzx stream: this kind of .xip is not known here')
    most, = struct.unpack('>Q', read(8, 'the stream'))
    waiting, index = collections.deque(), 0
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        while size or waiting:
            while size and len(waiting) < 2 * workers:
                full, stored = struct.unpack('>QQ', read(16, 'chunk %d' % index))
                if not 0 < stored <= full <= min(most, MAX_CHUNK):
                    raise Refused('chunk %d has a size that cannot be' % index)
                waiting.append(pool.submit(unpacked, index, full, read(stored, 'chunk %d' % index)))
                index += 1
            yield waiting.popleft().result()


class Stream:
    """The chunks as one stream, read in order"""

    def __init__(self, parts):
        self.parts, self.rest, self.at = iter(parts), b'', 0

    def read(self, size):
        out = []
        while size:
            if self.at == len(self.rest):
                self.rest, self.at = next(self.parts, b''), 0
                if not self.rest:
                    break
            piece = self.rest[self.at:self.at + size]
            out.append(piece)
            self.at += len(piece)
            size -= len(piece)
        return b''.join(out)

    def pieces(self, size, what):
        while size:
            piece = exact(self.read, min(size, 1 << 20), what)
            size -= len(piece)
            yield piece


def entries(stream):
    """(name, mode, link group, number of links, time, size) of each entry; the caller reads its data before it asks for the next."""
    while True:
        head = exact(stream.read, 76, 'an entry')
        if not re.fullmatch(rb'070707[0-7]{70}', head):
            raise Refused('Content holds something else than an old portable cpio archive')
        device, inode, mode, links = head[6:12], head[12:18], int(head[18:24], 8), int(head[36:42], 8)
        name = exact(stream.read, int(head[59:65], 8), 'a name')
        if len(name) > 4096 or name[-1:] != b'\0' or b'\0' in name[:-1]:
            raise Refused('a name in the archive is not one')
        name = name[:-1].decode()
        if name == 'TRAILER!!!':
            return
        yield name, mode, (device, inode), links, int(head[48:59], 8), int(head[65:76], 8)


def places(wanted):
    """{folder in Xcode: its place in the folder that is made}, for the SDKs of WANTED and, with the simulator's, the test files"""
    sdks = {SDK % (one, one): one + '.sdk/' for one in wanted}
    return {**sdks, **TESTS} if 'iPhoneSimulator' in wanted else sdks


def inside(name, taken):
    """NAME's path below the folder that is made, by the places TAKEN; None for everything else in Xcode."""
    name = name.removeprefix('./')
    parts = name.split('/')
    if name in ('', '.') or not APP.fullmatch(parts[0]):
        return None
    if '..' in parts or '' in parts or '.' in parts or len(parts) > 64:
        raise Refused('a name in the archive leads elsewhere: %r' % name)
    rest = '/'.join(parts[1:]) + '/'
    return next((made + rest[len(top):-1] for top, made in taken.items() if rest.startswith(top) and rest != top), None)


def stays(path, target):
    """Whether the link at PATH to TARGET stays in the SDK (or in the test files), by the names alone"""
    at = os.path.normpath(os.path.join(os.path.dirname(path), target))
    return bool(target) and not os.path.isabs(target) and at.split('/')[0] == path.split('/')[0]


def take(stream, folder, wanted):
    """Write the SDKs WANTED (and the test files with the simulator's) into the new, empty FOLDER. Returns {folder there: how many files}."""
    links, whole, empty, total = {}, {}, collections.defaultdict(list), collections.Counter()
    known, taken, count = {''}, places(wanted), collections.Counter()
    for name, mode, group, many, when, size in entries(stream):
        path = inside(name, taken)
        if path is None:
            for _ in stream.pieces(size, name):
                pass
            continue
        top = path.split('/')[0]
        count[top] += 1
        total[top] += size
        if count[top] > MAX_FILES or total[top] > MAX_BYTES:
            raise Refused('the SDK in this archive is larger than any known one')
        out = os.path.join(folder, path)
        if stat.S_ISDIR(mode):
            os.makedirs(out, 0o755, exist_ok=True)
            known.add(path)
            continue
        if os.path.dirname(path) not in known:
            os.makedirs(os.path.dirname(out), 0o755, exist_ok=True)
            known.add(os.path.dirname(path))
        if path in links:
            raise Refused('%s is in the archive twice' % path)
        if stat.S_ISLNK(mode):
            if size > 4096:
                raise Refused('the link %s has a target that cannot be' % path)
            links[path] = b''.join(stream.pieces(size, name)).decode()
        elif stat.S_ISREG(mode):
            try:
                descriptor = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            except FileExistsError:
                raise Refused('%s is in the archive twice' % path)
            with os.fdopen(descriptor, 'wb') as made:
                for piece in stream.pieces(size, name):
                    made.write(piece)
                made.flush()
                os.fchmod(descriptor, 0o755 if mode & 0o100 else 0o644)
                os.utime(descriptor, (when, when))
            if many > 1:                # several names of one file: one of them carries the bytes
                if size:
                    whole.setdefault(group, out)
                else:
                    empty[group].append(out)
        else:
            raise Refused('%s is a device or a pipe' % path)
    for group, others in empty.items():
        for out in others if group in whole else ():
            os.unlink(out)
            os.link(whole[group], out)
    for path, target in links.items():
        if not stays(path, target):
            raise Refused('the link %s leads out of the SDK' % path)
        os.symlink(target, os.path.join(folder, path))
    for path in links:                      # and with all of them there: one may lead through another
        top = os.path.join(os.path.realpath(folder), path.partition('/')[0], '')
        if not os.path.realpath(os.path.join(folder, path)).startswith(top):
            raise Refused('the link %s leads out of the SDK' % path)
    return count


def install(xip, folder, wanted=('iPhoneSimulator',)):
    """[what is known of each SDK of WANTED], after they lie in FOLDER"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix='.sdk-', dir=folder))
    new = work / 'new'
    try:
        for one in wanted:
            (new / (one + '.sdk')).mkdir(mode=0o755, parents=True)
        with open(xip, 'rb') as f:
            offset, size, name, want = content(f)
            f.seek(offset)
            seen, stream = hashlib.new(name), None
            stream = Stream(chunks(f, size, seen.update))
            count = take(stream, new, wanted)
            while stream.read(1 << 20):          # to the end, for the checksum
                pass
        if seen.hexdigest() != want:
            raise Refused('Content does not match its checksum: is the download complete?')
        made = []
        for one in wanted:
            try:
                settings = json.loads((new / (one + '.sdk') / 'SDKSettings.json').read_text())
                made.append(dict(sdk=settings['CanonicalName'], version=settings['Version'], files=count[one + '.sdk'], xip=os.path.basename(xip)))
            except (OSError, ValueError, KeyError):
                settings = {}
            if not settings.get('CanonicalName', '').startswith(NAMES[one][0]):
                raise Refused('there is no %s in this archive' % NAMES[one][1])
        (work / 'from.json').write_text(json.dumps(made, indent=1) + '\n')
        for one in [each + '.sdk' for each in wanted] + ['tests'] * ('iPhoneSimulator' in wanted):
            old = folder / one
            if old.exists():
                old.rename(work / ('before-' + one))
            if (new / one).exists():
                (new / one).rename(old)
        (work / 'from.json').replace(folder / 'from.json')
        return made
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    if len(sys.argv) < 3 or not set(sys.argv[3:]) <= set(NAMES):
        sys.exit('usage: xip_sdk.py XCODE.xip FOLDER [iPhoneSimulator] [iPhoneOS]')
    try:
        result = install(sys.argv[1], sys.argv[2], tuple(dict.fromkeys(sys.argv[3:])) or ('iPhoneSimulator',))
    except (Refused, OSError, lzma.LZMAError, zlib.error, ET.ParseError, UnicodeDecodeError, ValueError) as error:
        sys.exit('xip_sdk.py: %s: %s' % (sys.argv[1], error))
    for one in result:
        print('%(sdk)s, %(files)d files, out of %(xip)s' % one)
