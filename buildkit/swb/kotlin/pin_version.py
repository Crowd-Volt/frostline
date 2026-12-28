#!/usr/bin/env python3
"""Add a version of Kotlin to pins.json, one that was published after these tools.

  python3 pin_version.py X.Y.Z

Reads JetBrains' distribution of it for Linux on x86_64 once from Maven Central (about 220 MB, nothing is kept), compares it with the sum that is published beside it, and writes its sha256
down. A Kotlin that is newer than the newest one that links here needs more than a sum (native.py says what)."""
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent)]
from kotlin import native  # noqa: E402
from listen import Fail  # noqa: E402

LIST = HERE / 'pins.json'


def add(version, opened=urllib.request.urlopen):
    known = native.numbers(version)
    if not known or not native.OLDEST <= known <= native.numbers(native.linking()[-1]):
        raise Fail('these tools link Kotlin %d.%d to %d.%d; %s is none of these' % (*native.OLDEST, *native.numbers(native.linking()[-1]), version))
    url, one, other = native.PINS['kotlin']['url'].format(version), hashlib.sha256(), hashlib.sha1()
    with opened(url) as stream:
        while part := stream.read(1 << 20):
            one.update(part)
            other.update(part)
    with opened(url + '.sha1') as stream:
        said = stream.read().decode().split()[0]
    if said != other.hexdigest():
        raise Fail('%s is not what Maven Central says it is: its sha1 is %s and not %s' % (url, other.hexdigest(), said))
    pins = json.loads(LIST.read_text())
    pins['kotlin']['sha256'][version] = one.hexdigest()
    LIST.write_text(json.dumps(pins, indent=1) + '\n')


if __name__ == '__main__':
    if len(sys.argv) != 2 or sys.argv[1].startswith('-'):
        sys.exit(__doc__)
    try:
        add(sys.argv[1])
        print('%s is in %s' % (sys.argv[1], LIST))
    except (Fail, OSError) as error:
        sys.exit('error: %s' % error)
