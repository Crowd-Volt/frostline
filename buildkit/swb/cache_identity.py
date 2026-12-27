"""cache_identity.py KIT SDK: the folder for everything that is compiled once and used by many builds (modules of the SDK).

Its name comes from the kit and the SDK, down to size and time of the programs that compile: what one compiler made, another one must not read."""
import hashlib
import os
import sys
from pathlib import Path

PROGRAMS = ('swift/usr/bin/swift-frontend', 'swift/usr/bin/clang', 'swift/usr/bin/swift-driver', 'llvm23/bin/lld', 'libexec/swbuild/swbuild', 'libexec/swbuild/SWBBuildServiceBundle')


def folder(kit, sdk):
    kit, sdk = Path(kit).resolve(), Path(sdk).resolve()
    known = hashlib.sha256(('%s\0%s\0' % (kit, sdk)).encode())
    for path in (kit / 'VERSION', sdk / 'SDKSettings.json'):
        known.update(path.read_bytes() if path.is_file() else b'none')
    for path in (kit / name for name in PROGRAMS):
        known.update(('%s %d %d' % (path.name, path.stat().st_size, path.stat().st_mtime_ns)).encode() if path.exists() else b'none')
    return Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'buildkit' / known.hexdigest()[:24]


if __name__ == '__main__':
    print(folder(*sys.argv[1:]))
