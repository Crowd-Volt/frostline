#!/usr/bin/env python3
"""frostline_mount.py (canon4.11): the installed kit's privileged mount helper, run as root through one sudoers entry
(install.sh), like killrun.py. It replaces lab 4's `sudo -n mount` STOPGAP (L4-0039 tmpfs prefix, L4-0052 read-only view)
with exactly two mount shapes, both inside the frostline state root and owned by the calling user:

  mount --bind -o ro VIEW TARGET   VIEW   = STATE/protected/views/<64 hex>/runtime-resources (a directory)
                                   TARGET = STATE/dn-<8 hex>/p/runtime-resources (an empty directory), or
                                            STATE/sr-<8 hex>/p/runtime-resources (lsd's stable simulator root, canon4.12 r18)
  tmpfs PREFIX BYTES               PREFIX = STATE/dn-<8 hex>/p (an empty directory); 256 MiB <= BYTES <= 1/4 MemTotal
  umount [-l] PATH                 PATH   = one of the two targets above, and currently a mount point

STATE comes from /etc/frostline/state (written by install.sh), never from the caller. Every path is resolved and checked
(no symlink components, owner = SUDO_UID); anything else is refused with exit 2. STOPGAP (removal plan): the launch
unit's private mount namespace owns prefix mounts.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

HEX8, HEX64 = re.compile(r'dn-[0-9a-f]{8}'), re.compile(r'[0-9a-f]{64}')
SR8 = re.compile(r'sr-[0-9a-f]{8}')   # canon4.12 r18: lsd's stable simulator root (run.py --stable-simulator-root)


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


def main(argv):
    if os.geteuid() != 0:
        refuse('must run as root (sudo)')
    uid, gid = int(os.environ.get('SUDO_UID', '-1')), int(os.environ.get('SUDO_GID', '-1'))
    if uid <= 0:
        refuse('no unprivileged SUDO_UID')
    state = state_root()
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
