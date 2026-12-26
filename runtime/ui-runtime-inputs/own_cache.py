"""The library cache a runtime brings itself (iOS 27.2 does), admitted for one launch.

The libraries of such a runtime are in no file of their own: every process maps Apple's cache out of the sealed layer, and none
can start without it. So nothing is built, copied or kept here, and there is no way to go on without: admit() returns, or the
launch stops with the sentence it raises.

What is checked is read from the very files that the processes map, never from a receipt beside them:
  1. the main file is a simulator cache for arm64 and has the UUID this runtime's descriptor names;
  2. every file the main one lists is there, a regular file, and has the UUID the main one lists for it (dyld asks the same);
  3. the identity of each image is the UUID in the cache's own table, for the callers that pin one (image()).
That the files are Apple's bytes is the layer's own check (base_layer.py), which every launch makes before this one.
"""
import os
from pathlib import Path
import re
import stat
import struct

MAGIC = b'dyld_v1   arm64\0'
IOS_SIMULATOR = 7
UUID, IMAGES_TEXT, PLATFORM, SUB_CACHES = 0x58, 0x88, 0xd8, 0x188   # dyld_cache_format.h, struct dyld_cache_header
HEADER = 0x1d0                    # up to cacheSubType: a header this long lists its other files with their suffixes
SUFFIX = re.compile(r'\.[0-9A-Za-z.]{1,30}')


class Refused(ValueError):
    pass


def _open(directory, name):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
    except OSError as e:
        raise Refused('the runtime\'s library cache has no %s: %s' % (name, e.strerror)) from None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise Refused('the runtime\'s library cache: %s is not a regular file' % name)
    return fd


def _header(fd, name):
    h = os.pread(fd, HEADER, 0)
    if len(h) < HEADER or h[:16] != MAGIC or struct.unpack_from('<I', h, 16)[0] < HEADER:
        raise Refused('the runtime\'s library cache: %s is not an arm64 cache of the layout this kit reads' % name)
    return h


def _table(fd, name, offset, count, size, limit):
    """COUNT entries of SIZE bytes at OFFSET of the file open on FD."""
    if not 0 <= count <= limit:
        raise Refused('the runtime\'s library cache: %s has a table of %d entries' % (name, count))
    raw = os.pread(fd, count * size, offset)
    if len(raw) != count * size:
        raise Refused('the runtime\'s library cache: %s ends inside a table' % name)
    return [raw[i * size:(i + 1) * size] for i in range(count)]


def admit(layer_root, row):
    """{'directory', 'uuid', 'files': {name: uuid}, 'images': {install path: uuid}} of the cache that ROW (the descriptor's
    own_cache: directory, stem, uuid) names below LAYER_ROOT; Refused otherwise."""
    directory = Path(layer_root) / row['directory']
    if directory.resolve() != directory:
        raise Refused('the runtime\'s library cache is not a folder of its layer: %s' % directory)
    try:
        dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as e:
        raise Refused('this iOS runtime has no library cache at %s: %s' % (directory, e.strerror)) from None
    try:
        main = _open(dfd, row['stem'])
        try:
            h = _header(main, row['stem'])
            uuid = h[UUID:UUID + 16].hex()
            if uuid != row['uuid']:
                raise Refused('the runtime\'s library cache is %s, this kit knows %s' % (uuid, row['uuid']))
            platform = struct.unpack_from('<I', h, PLATFORM)[0]
            if platform != IOS_SIMULATOR:
                raise Refused('the runtime\'s library cache is for platform %d, not the iOS simulator' % platform)
            files = {row['stem']: uuid}
            offset, count = struct.unpack_from('<II', h, SUB_CACHES)
            for e in _table(main, row['stem'], offset, count, 56, 64):
                suffix = e[24:].split(b'\0', 1)[0].decode('ascii', 'replace')
                if not SUFFIX.fullmatch(suffix):
                    raise Refused('the runtime\'s library cache names a file %r' % suffix)
                name = row['stem'] + suffix
                fd = _open(dfd, name)
                try:
                    got = _header(fd, name)[UUID:UUID + 16]
                finally:
                    os.close(fd)
                if got != e[:16]:
                    raise Refused('the runtime\'s library cache: %s is not the file that belongs to it' % name)
                files[name] = got.hex()
            offset, count = struct.unpack_from('<QQ', h, IMAGES_TEXT)
            images = {}
            for e in _table(main, row['stem'], offset, count, 32, 100000):
                raw = os.pread(main, 1024, struct.unpack_from('<I', e, 28)[0]).split(b'\0', 1)[0]
                images[raw.decode('utf-8', 'replace')] = e[:16].hex()
            if not images:
                raise Refused('the runtime\'s library cache lists no library')
        finally:
            os.close(main)
    finally:
        os.close(dfd)
    return {'directory': str(directory), 'uuid': uuid, 'files': files, 'images': images}


def image(cache, install, uuid):
    """INSTALL when the admitted cache holds it with this UUID; Refused otherwise: a build without a row is never guessed."""
    if uuid is None:
        raise Refused('this kit has no row for %s of this iOS runtime' % install)
    got = cache['images'].get(install)
    if got != uuid:
        raise Refused('%s of this iOS runtime is %s, this kit knows %s' % (install, got or 'not in its library cache', uuid))
    return install
