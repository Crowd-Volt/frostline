#!/usr/bin/env python3
"""toolchain.py LOCK DST: a build host's compiler lane at DST (/opt/frostline-toolchain), where a device namespace sees it.

A kit records its prebuilt tool steps by running them (variant pbrec, kit/build.sh --record-prebuilt): the recording launches go
through the installed route, whose device namespace hides the build account's home (frostline_nsd.hide_state_and_home), where
the native-build lane lives. dev_build.py builds with the same lane (DEV-OVERLAY.md).
This copies the trees the compiler lock names (LOCK: runtime/arm-hello/hello.lock.json `compiler`: its `root` and `trees`) to
DST, owned by root and writable by no one else, and rewrites each ELF RUNPATH that names the old root to the same folders by
$ORIGIN (cctools' ld names its libraries by absolute path): a shorter string, written in place. Nothing else of the lane is
copied (it holds more than a toolchain). Run as root on the build host; the kit's lock names DST (make_kit412.py TOOLCHAIN).
Idempotent: DST is rebuilt beside and swapped in.
"""
import json
import os
import shutil
import struct
import sys

DT_RPATH, DT_RUNPATH = 15, 29


def runpath_fix(path, old_root, new_root):
    """Rewrite the RUNPATH/RPATH entries of the ELF at path that lie under old_root to $ORIGIN paths of the same folders under
    new_root. Returns the new string, or None when there was nothing to change."""
    with open(path, 'r+b') as f:
        head = f.read(64)
        if head[:4] != b'\x7fELF' or head[4] != 2 or head[5] != 1:
            return None   # only little-endian ELF64 (the lane is linux-arm64)
        shoff, = struct.unpack_from('<Q', head, 0x28)
        shentsize, shnum, shstrndx = struct.unpack_from('<HHH', head, 0x3A)
        f.seek(shoff)
        table = f.read(shentsize * shnum)
        sections = [struct.unpack_from('<IIQQQQIIQQ', table, i * shentsize) for i in range(shnum)]
        dynamic = next((s for s in sections if s[1] == 6), None)   # SHT_DYNAMIC
        if dynamic is None:
            return None
        dynstr = sections[dynamic[6]]   # sh_link of .dynamic is .dynstr
        f.seek(dynamic[4])
        dyn = f.read(dynamic[5])
        offsets = [struct.unpack_from('<qQ', dyn, i)[1] for i in range(0, len(dyn), 16)
                   if struct.unpack_from('<qQ', dyn, i)[0] in (DT_RPATH, DT_RUNPATH)]
        changed = None
        for off in offsets:
            f.seek(dynstr[4] + off)
            raw = f.read(dynstr[5] - off).split(b'\0', 1)[0]
            parts = raw.decode().split(':')
            here = os.path.dirname(os.path.join(new_root, os.path.relpath(path, new_root)))
            new = []
            for p in parts:
                if p == old_root or p.startswith(old_root + '/'):
                    p = '$ORIGIN/' + os.path.relpath(new_root + p[len(old_root):], here)
                new.append(p)
            text = ':'.join(new).encode()
            if text == raw:
                continue
            if len(text) > len(raw):
                raise SystemExit('toolchain: %s: the new RUNPATH is longer than the old one' % path)
            f.seek(dynstr[4] + off)
            f.write(text + b'\0' * (len(raw) - len(text)))
            changed = text.decode()
        return changed


def main(lock_path, dst):
    if os.geteuid() != 0:
        raise SystemExit('toolchain: run as root')
    compiler = json.load(open(lock_path))['compiler']
    root = compiler['root'].rstrip('/')
    trees = sorted(set(compiler['trees'].values()))
    work = dst.rstrip('/') + '.new'
    shutil.rmtree(work, ignore_errors=True)
    for rel in trees:
        os.makedirs(os.path.dirname(os.path.join(work, rel)), exist_ok=True)
        shutil.copytree(os.path.join(root, rel), os.path.join(work, rel), symlinks=True)
    fixed = []
    for top, _, names in os.walk(work):
        for name in names:
            p = os.path.join(top, name)
            if not os.path.islink(p) and os.path.isfile(p):
                done = runpath_fix(p, root, work)
                if done:
                    fixed.append((os.path.relpath(p, work), done))
            os.lchown(p, 0, 0)
            if not os.path.islink(p):
                os.chmod(p, os.stat(p).st_mode & 0o755)
        os.chown(top, 0, 0)
        os.chmod(top, 0o755)
    old = dst.rstrip('/') + '.old'
    shutil.rmtree(old, ignore_errors=True)
    if os.path.exists(dst):
        os.rename(dst, old)
    os.rename(work, dst)
    shutil.rmtree(old, ignore_errors=True)
    for rel, text in fixed:
        print('RUNPATH %s -> %s' % (rel, text))
    print('TOOLCHAIN OK %s: %s (%d RUNPATHs rewritten)' % (dst, ', '.join(trees), len(fixed)))


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit(__doc__.splitlines()[0])
    main(sys.argv[1], sys.argv[2])
