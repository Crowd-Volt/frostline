#!/usr/bin/env python3
"""A copy of a finished app that also loads FLBLive.dylib, for `flb dev`.

The build is not touched: what flb builds never holds the helper. The app's program names UIKit (or Foundation) by its path in a load command; the copy names
our library there, which hands on both frameworks. That entry gets shorter, so nothing in the program moves. The simulator does not check the signature of an
app, so nothing is signed again.

The copy shares its blocks with the build where the file system can do that, and is no part of it: a later build may change its own files in place."""
import json
import os
import plistlib
import shutil
import struct
import subprocess
from pathlib import Path

LIBRARY, CARD = 'FLBLive.dylib', 'FLBLive.json'
NAME = b'@executable_path/' + LIBRARY.encode()
LOADS = (0xC, 0x80000018, 0x8000001F)  # LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB, LC_REEXPORT_DYLIB


class CannotCarry(Exception):
    pass


def loads(program):
    """[(offset of the command, its size, offset of the path in it, the path)] of a thin 64-bit Mach-O."""
    magic, _, _, _, count = struct.unpack_from('<5I', program)
    if magic != 0xFEEDFACF:
        raise CannotCarry('its program is not a thin 64-bit one')
    at, found = 32, []
    for _ in range(count):
        command, size = struct.unpack_from('<2I', program, at)
        if command in LOADS:
            (offset,) = struct.unpack_from('<I', program, at + 8)
            found.append((at, size, offset, bytes(program[at + offset:at + size]).split(b'\0')[0]))
        at += size
    return found


def carry(program):
    """PROGRAM with our library in the place of UIKit's or Foundation's."""
    there = {path: (at, size, offset) for at, size, offset, path in loads(program)}
    if NAME in there:
        return program
    for framework in (b'UIKit', b'Foundation'):
        at, size, offset = there.get(b'/System/Library/Frameworks/%s.framework/%s' % (framework, framework), (0, 0, 0))
        if size - offset > len(NAME):
            changed = bytearray(program)
            changed[at + offset:at + size] = NAME.ljust(size - offset, b'\0')
            return bytes(changed)
    raise CannotCarry('its program names neither UIKit nor Foundation by itself')


def copy(app, to, library, card):
    """APP at TO, with LIBRARY and CARD (the number of this copy, its key, the port), readable for this account alone."""
    app, to = Path(app), Path(to)
    program = plistlib.loads((app / 'Info.plist').read_bytes())['CFBundleExecutable']
    changed = carry((app / program).read_bytes())
    if to.exists():
        shutil.rmtree(to)
    to.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(to.parent, 0o700)
    subprocess.run(['cp', '-a', '--reflink=auto', '--', str(app), str(to)], check=True)
    mode = (app / program).stat().st_mode & 0o777
    for name, data, rights in ((program, changed, mode), (LIBRARY, Path(library).read_bytes(), 0o755), (CARD, json.dumps(card).encode(), 0o600)):
        (to / name).unlink(missing_ok=True)
        fd = os.open(to / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, rights)
        with os.fdopen(fd, 'wb') as file:
            file.write(data)
        os.chmod(to / name, rights)
    return to


def carries(app):
    """Whether anything of the helper is in APP. True for a copy made here, and for nothing that a build makes."""
    for root, _, files in os.walk(app):
        for name in files:
            if name in (LIBRARY, CARD):
                return True
            path = os.path.join(root, name)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            with open(path, 'rb') as file:
                if file.read(4) == b'\xcf\xfa\xed\xfe':
                    file.seek(0)
                    data = file.read()
                    if NAME in data or b'flb_live_redraw' in data:
                        return True
    return False
