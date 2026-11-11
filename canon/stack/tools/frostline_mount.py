#!/usr/bin/env python3
"""frostline_mount.py (canon4.11): the installed kit's privileged mount helper, run as root through one sudoers entry
(install.sh), like killrun.py. It replaces lab 4's `sudo -n mount` STOPGAP (L4-0039 tmpfs prefix, L4-0052 read-only view)
with exactly two mount shapes, both inside the frostline state root and owned by the calling user:

  mount --bind -o ro VIEW TARGET   VIEW   = STATE/protected/views/<64 hex>/runtime-resources (a directory)
                                   TARGET = STATE/dn-<8 hex>/p/runtime-resources (an empty directory), or
                                            STATE/sr-<8 hex>/p/runtime-resources (lsd's stable simulator root, canon4.12 r18)
  tmpfs PREFIX BYTES               PREFIX = STATE/dn-<8 hex>/p (an empty directory); 256 MiB <= BYTES <= 1/4 MemTotal
  umount [-l] PATH                 PATH   = one of the two targets above, and currently a mount point

canon4.26 (SLIM-PROFILE §1): the sealed runtime layer as a read-only squashfs image, kit-pinned (stack/setup/images.json):

  image-install KEY                stdin -> STATE/images/KEY.sqsh (root:root 0444 in a root-owned 0755 directory), sha256
                                   and size checked while it is written against the kit pin; anything else is removed again
  image-mount KEY                  mount -t squashfs -o loop,ro,nodev,nosuid STATE/images/KEY.sqsh
                                   STATE/cache/runtimes/KEY/RuntimeRoot (an empty directory owned by the calling user)
  image-umount KEY                 umount that target if it is a mount point
  image-remove KEY                 delete STATE/images/KEY.sqsh (refused while it is mounted)
  image-boot                       as root at boot (no SUDO_UID; frostline-image.service): image-mount every installed
                                   image whose target exists, for the owner of the state root

Root only ever mounts an image whose bytes it hashed itself on the way in, so the service user cannot hand the kernel a
crafted file system: the image is root-owned after the check and is never rewritten.

STATE comes from /etc/frostline/state (written by install.sh), never from the caller. Every path is resolved and checked
(no symlink components, owner = SUDO_UID); anything else is refused with exit 2. STOPGAP (removal plan): the launch
unit's private mount namespace owns prefix mounts.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HEX8, HEX64 = re.compile(r'dn-[0-9a-f]{8}'), re.compile(r'[0-9a-f]{64}')
SR8 = re.compile(r'sr-[0-9a-f]{8}')   # canon4.12 r18: lsd's stable simulator root (run.py --stable-simulator-root)
KEY = re.compile(r'ios-[0-9]+\.[0-9]+(\.[0-9]+)?-[0-9A-Z]+-arm64')   # canon4.26: a runtime key (frostline_setup BUILDS)
IMAGE_PINS = Path(__file__).resolve().parents[1] / 'setup' / 'images.json'   # the kit's own (root-owned) pin table


def refuse(why):
    print('frostline_mount: refused: ' + why, file=sys.stderr)
    sys.exit(2)


def state_root():
    try:
        s = Path(open('/etc/frostline/state').read().strip())
    except OSError:
        refuse('no /etc/frostline/state')
    if not s.is_absolute() or os.path.realpath(s) != str(s):
        refuse('state root is not a canonical absolute path')
    return s


def owned_dir(p, uid):
    st = os.lstat(p)
    if not os.path.isdir(p) or os.path.islink(p) or st.st_uid != uid:
        refuse('%s is not a directory owned by uid %d' % (p, uid))


def canonical(p):
    p = Path(p)
    if not p.is_absolute() or os.path.realpath(p) != str(p):
        refuse('%s is not canonical (symlink component or relative)' % p)
    return p


def is_prefix(p, state):
    return p.parent.parent == state and HEX8.fullmatch(p.parent.name) and p.name == 'p'


def is_view_target(p, state):
    stable = p.parent.parent.parent == state and SR8.fullmatch(p.parent.parent.name) and p.parent.name == 'p'   # canon4.12 r18
    return p.name == 'runtime-resources' and (is_prefix(p.parent, state) or bool(stable))


def is_mountpoint(p):
    with open('/proc/self/mountinfo') as f:
        return any(line.split()[4] == str(p) for line in f)


def image_pin(key):
    if not KEY.fullmatch(key):
        refuse('%r is not a runtime key' % key)
    try:
        pins = json.loads(IMAGE_PINS.read_text())
    except (OSError, ValueError):
        refuse('no image pin table %s' % IMAGE_PINS)
    pin = pins.get('images', {}).get(key)
    if not pin or not re.fullmatch(r'[0-9a-f]{64}', pin.get('sha256', '')) or not isinstance(pin.get('bytes'), int):
        refuse('this kit pins no runtime image for %s' % key)
    return pin


def images_dir(state):
    d = state / 'images'
    if not os.path.lexists(d):
        os.mkdir(d, 0o755)
        os.chown(d, 0, 0)
    st = os.lstat(d)
    if not os.path.isdir(d) or os.path.islink(d) or st.st_uid != 0 or st.st_mode & 0o022:
        refuse('%s is not a root-owned directory' % d)
    return d


def image_target(state, key, uid):
    layer = state / 'cache' / 'runtimes' / key
    target = layer / 'RuntimeRoot'
    for p in (state / 'cache', state / 'cache' / 'runtimes', layer, target):
        if os.path.realpath(p) != str(p):
            refuse('%s is not canonical (symlink component)' % p)
    owned_dir(layer, uid)
    owned_dir(target, uid)
    return target


def image_install(state, key):
    pin = image_pin(key)
    d = images_dir(state)
    final, tmp = d / (key + '.sqsh'), d / ('.%s.%d.partial' % (key, os.getpid()))
    if os.path.lexists(final):
        refuse('%s exists (image-remove it first)' % final)
    t0, h, n = time.monotonic(), hashlib.sha256(), 0
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    ok = False
    try:
        src = sys.stdin.buffer
        while True:
            b = src.read(1 << 22)
            if not b:
                break
            n += len(b)
            if n > pin['bytes']:
                break
            h.update(b)
            mv = memoryview(b)
            while mv:
                mv = mv[os.write(fd, mv):]
        os.fsync(fd)
        ok = n == pin['bytes'] and h.hexdigest() == pin['sha256']
    finally:
        os.close(fd)
        if not ok:
            os.unlink(tmp)
    if not ok:
        print(json.dumps({'ok': False, 'bytes': n, 'want_bytes': pin['bytes']}))
        refuse('the image is not the one this kit pins for %s (%d bytes read; nothing was kept)' % (key, n))
    os.chmod(tmp, 0o444)
    os.rename(tmp, final)
    dfd = os.open(d, os.O_RDONLY)
    os.fsync(dfd)
    os.close(dfd)
    print(json.dumps({'ok': True, 'path': str(final), 'bytes': n, 'sha256': h.hexdigest(), 'seconds': round(time.monotonic() - t0, 1)}))
    return 0


def image_file(state, key):
    image_pin(key)
    f = images_dir(state) / (key + '.sqsh')
    st = os.lstat(f) if os.path.lexists(f) else None
    if st is None or not os.path.isfile(f) or os.path.islink(f) or st.st_uid != 0 or st.st_mode & 0o222:
        refuse('%s is not an installed image (frostline setup --import-image)' % f)
    with open(f, 'rb') as fh:
        if fh.read(4) != b'hsqs':
            refuse('%s is not a squashfs image' % f)
    return f


def image_mount(state, key, uid):
    f, target = image_file(state, key), image_target(state, key, uid)
    if is_mountpoint(target):
        return 0
    # the target is opened without following links and mounted through its descriptor (no path swap between the check
    # and the mount: the calling user owns the layer directory)
    fd = os.open(target, os.O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        st = os.fstat(fd)
        if st.st_uid != uid or os.listdir(target):
            refuse('target %s is not an empty directory owned by uid %d' % (target, uid))
        if (st.st_dev, st.st_ino) != (os.lstat(target).st_dev, os.lstat(target).st_ino):
            refuse('target %s changed while it was checked' % target)
        return subprocess.run(['mount', '--no-canonicalize', '-t', 'squashfs', '-o', 'loop,ro,nodev,nosuid', str(f),
                               '/proc/self/fd/%d' % fd], stdin=subprocess.DEVNULL, pass_fds=(fd,)).returncode
    finally:
        os.close(fd)


def main(argv):
    if os.geteuid() != 0:
        refuse('must run as root (sudo)')
    if argv == ['image-boot'] and 'SUDO_UID' not in os.environ:   # canon4.26: systemd at boot, as root
        state = state_root()
        uid, rc = os.lstat(state).st_uid, 0
        d = state / 'images'
        for f in sorted(d.glob('*.sqsh')) if d.is_dir() else []:
            key = f.name[:-len('.sqsh')]
            if KEY.fullmatch(key) and (state / 'cache' / 'runtimes' / key / 'RuntimeRoot').is_dir():
                rc |= image_mount(state, key, uid)
        return rc
    uid, gid = int(os.environ.get('SUDO_UID', '-1')), int(os.environ.get('SUDO_GID', '-1'))
    if uid <= 0:
        refuse('no unprivileged SUDO_UID')
    state = state_root()
    if len(argv) == 2 and argv[0] in ('image-install', 'image-mount', 'image-umount', 'image-remove'):   # canon4.26
        key = argv[1]
        if argv[0] == 'image-install':
            return image_install(state, key)
        if argv[0] == 'image-mount':
            return image_mount(state, key, uid)
        if argv[0] == 'image-umount':
            target = image_target(state, key, uid)
            return subprocess.run(['umount', str(target)], stdin=subprocess.DEVNULL).returncode if is_mountpoint(target) else 0
        f = images_dir(state) / (key + '.sqsh')
        image_pin(key)
        layer_target = state / 'cache' / 'runtimes' / key / 'RuntimeRoot'
        if os.path.isdir(layer_target) and is_mountpoint(layer_target):
            refuse('%s is mounted (image-umount it first)' % f)
        if os.path.lexists(f):
            os.unlink(f)
        return 0
    if argv[:4] == ['mount', '--bind', '-o', 'ro'] and len(argv) == 6:
        view, target = canonical(argv[4]), canonical(argv[5])
        views = state / 'protected' / 'views'
        if not (view.name == 'runtime-resources' and view.parent.parent == views and HEX64.fullmatch(view.parent.name)):
            refuse('view %s is not STATE/protected/views/<generation>/runtime-resources' % view)
        if not is_view_target(target, state):
            refuse('target %s is not STATE/dn-*/p/runtime-resources' % target)
        owned_dir(view, uid)
        owned_dir(target, uid)
        if os.listdir(target):
            refuse('target %s is not empty' % target)
        cmd = ['mount', '--bind', '-o', 'ro', str(view), str(target)]
    elif argv[:1] == ['tmpfs'] and len(argv) == 3:
        prefix = canonical(argv[1])
        if not is_prefix(prefix, state):
            refuse('prefix %s is not STATE/dn-*/p' % prefix)
        owned_dir(prefix, uid)
        if os.listdir(prefix):
            refuse('prefix %s is not empty' % prefix)
        size = int(argv[2])
        total = os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES')
        if not (256 << 20) <= size <= total // 4:
            refuse('size %d outside 256 MiB .. 1/4 of memory' % size)
        cmd = ['mount', '-t', 'tmpfs', '-o', 'size=%d,mode=0700,uid=%d,gid=%d,nosuid,nodev' % (size, uid, gid), 'tmpfs', str(prefix)]
    elif argv[:1] == ['umount'] and len(argv) in (2, 3):
        path = canonical(argv[-1])
        if not (is_prefix(path, state) or is_view_target(path, state)):
            refuse('%s is not a frostline prefix or view mount point' % path)
        if not is_mountpoint(path):
            return 0
        cmd = ['umount', '-l', str(path)]
    else:
        refuse('unsupported arguments %r' % (argv,))
    return subprocess.run(cmd, stdin=subprocess.DEVNULL).returncode


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
