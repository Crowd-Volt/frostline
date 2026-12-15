"""The compiler lane's root: the one resolver of hello.lock.json's compiler.root.

The lock names the root <NATIVE_BUILD>, never a host path. The real folder is the one a caller gives (--native-build), else
the one the box's administrator names in /etc/frostline/native-build (a root-owned file nobody else can write), else none:
the root stays <NATIVE_BUILD>, which is all a kit needs to replay its recorded tool steps (their keys hash that name). The
launcher (demoapp-launch/run.py), the kit's dev_build.py and ui-frame-probe all resolve it here."""
import os
import stat

NATIVE_BUILD = '<NATIVE_BUILD>'
CONFIG = '/etc/frostline/native-build'


def admin_bytes(path):
    """PATH's bytes when it is a regular file owned by root that nobody else can write; None when there is none."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError('%s must be a regular file owned by root that nobody else can write' % path)
        return stream.read()


def native_root(lock_root, given=None, read=admin_bytes, need=False):
    """The real native-build folder (an absolute, link-free directory), or <NATIVE_BUILD> when this box names none.
    LOCK_ROOT is hello.lock.json's compiler.root; READ returns CONFIG's bytes or None (a caller that trusts only its own
    reader of root-owned files passes it). NEED: the caller runs tools, so a box that names no folder is refused."""
    if lock_root != NATIVE_BUILD:
        raise ValueError('hello.lock.json compiler.root is %r: it must be %s, never a host path' % (lock_root, NATIVE_BUILD))
    if given is None:
        data = read(CONFIG)
        given = None if data is None else os.fsdecode(data).strip()
    if not given and need:
        raise ValueError('this box names no compiler lane to run tools with: an administrator writes its folder to %s' % CONFIG)
    if not given:
        return NATIVE_BUILD
    if not os.path.isabs(given) or given == os.sep or os.path.realpath(given) != given or not os.path.isdir(given):
        raise ValueError('the native-build folder %r must be an absolute, link-free directory' % given)
    return given
