#!/usr/bin/env python3
"""Which files of a folder tree are opened while this runs (inotify, no packages).

  opened.py ROOT OUT       watch every folder below ROOT until the file OUT.stop appears, then write the opened files' paths,
                           relative to ROOT, to OUT, one a line

The ParityLab job runs it over the installed kit during the device run, so "this script ran" is what happened and not a list
somebody keeps. OUT.ready appears once the watches are set. If the kernel dropped events it exits 1 and writes no OUT.
"""
from __future__ import annotations

import ctypes
import os
import select
import struct
import sys
from pathlib import Path

IN_OPEN, IN_ISDIR, IN_Q_OVERFLOW = 0x20, 0x40000000, 0x4000


def watch(root: Path, out: Path) -> int:
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    if fd < 0:
        raise OSError(ctypes.get_errno(), 'inotify_init1')
    folders: dict[int, str] = {}
    for folder, _, _ in os.walk(root):
        number = libc.inotify_add_watch(fd, os.fsencode(folder), IN_OPEN)
        if number < 0:
            raise OSError(ctypes.get_errno(), folder)
        folders[number] = os.path.relpath(folder, root)
    stop = Path(f'{out}.stop')
    Path(f'{out}.ready').write_text('')
    seen: set[str] = set()
    while True:
        last = stop.exists()
        while select.select([fd], [], [], 0 if last else 0.5)[0]:
            data, at = os.read(fd, 1 << 16), 0
            while at < len(data):
                number, mask, _, size = struct.unpack_from('iIII', data, at)
                name = os.fsdecode(data[at + 16:at + 16 + size].rstrip(b'\0'))
                at += 16 + size
                if mask & IN_Q_OVERFLOW:
                    print('opened.py: the kernel dropped events, so the list would be short', file=sys.stderr)
                    return 1
                if name and not mask & IN_ISDIR:
                    seen.add(os.path.normpath(os.path.join(folders[number], name)))
        if last:
            break
    out.write_text(''.join(path + '\n' for path in sorted(seen)))
    return 0


if __name__ == '__main__':
    raise SystemExit(watch(Path(sys.argv[1]).resolve(), Path(sys.argv[2])))
