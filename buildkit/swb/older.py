"""Whether the build tools are older than the Frostline on this machine: `frostline update` leaves them as they are"""
import json
import re
from pathlib import Path


def number(text):
    """the kit's release, with or without the word before it, as numbers that can be compared; () for a text without one"""
    found = re.search(r'(\d+)\.(\d+)\.(\d+)', text)
    return tuple(map(int, found.groups())) if found else ()


def than_frostline(kit, frostline='/opt/frostline'):
    """What to tell the person, or None. RELEASE is what setup.sh left in KIT; tools from before 0.6.0 have none"""
    try:
        here = number(json.loads((Path(frostline) / 'stack/KIT-RELEASE.json').read_text())['release'])
    except (OSError, ValueError, KeyError, TypeError):
        return None                                     # no Frostline here, or one of its own making
    mark = Path(kit) / 'RELEASE'
    ours = number(mark.read_text()) if mark.is_file() else ()
    if ours >= here:
        return None
    return 'the build tools in %s are %s, and Frostline here is build %s. Run buildkit/toolchain/setup.sh again, out of the files of the newer release; it makes only what changed' % (
        kit, 'from build %d.%d.%d' % ours if ours else 'older', '%d.%d.%d' % here)
