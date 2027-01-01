#!/usr/bin/env python3
"""toolset.py FOLDER SWIFT-FLAG... -- LINKER-FLAG... -- C-FLAG...: write a SwiftPM toolset with these flags for the target and print its path (bkit spm).

The file is named by its content. A file whose bytes differ (a write that was cut off) is written again."""
import hashlib
import json
import os
import sys
import tempfile


def toolset(folder, swift, linker, c):
    parts = {'swiftCompiler': swift, 'cCompiler': list(c), 'cxxCompiler': list(c), 'linker': linker}
    body = json.dumps({'schemaVersion': '1.0', **{name: {'extraCLIOptions': words} for name, words in parts.items()}}, indent=1).encode()
    path = os.path.join(folder, hashlib.sha256(body).hexdigest() + '.json')
    try:
        with open(path, 'rb') as stream:
            if stream.read() == body:
                return path
    except OSError:
        pass
    os.makedirs(folder, mode=0o700, exist_ok=True)
    handle, pending = tempfile.mkstemp(dir=folder, suffix='.tmp')
    try:
        with os.fdopen(handle, 'wb') as stream:
            stream.write(body)
        os.chmod(pending, 0o644)
        os.replace(pending, path)
    except OSError:
        os.unlink(pending)
        raise
    return path


if __name__ == '__main__':
    rest = sys.argv[2:]
    cut = rest.index('--')
    end = rest.index('--', cut + 1)
    try:
        print(toolset(sys.argv[1], rest[:cut], rest[cut + 1:end], rest[end + 1:]))
    except OSError as error:
        sys.exit('bkit: cannot write the SwiftPM toolset in %s: %s' % (sys.argv[1], error.strerror or error))
