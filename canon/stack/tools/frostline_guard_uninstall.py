#!/usr/bin/env python3
"""frostline_guard_uninstall.py (review 19): the guard units' teardown, an INSTALLER-ONLY entry point.

`install.sh --uninstall` runs this as root. No sudoers entry names this file, so a service-account or member sudo call
cannot reach it at all: sudo refuses the command before Python starts. The helper that the service account's wildcard
entry covers (frostline_mount.py) no longer carries the verb, so the teardown is not reachable through that grant either.

The work is the same critical section as before: one activation lock, live-forward check, stop/disable the units, remove
the unit files, daemon-reload, drop the guard table, then verify. A failed step stops the sequence and exits non-zero.
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def main():
    if os.geteuid() != 0 or os.getuid() != 0:
        print(json.dumps({'ok': False, 'error': 'permission',
                          'message': 'the guard unit uninstall runs as root from install.sh --uninstall only'}))
        return 1
    # Defense in depth: install.sh clears SUDO_UID for its own call. A non-zero value means a sudo walk-in, not the
    # installer's root shell.
    if os.environ.get('SUDO_UID') not in (None, '', '0'):
        print(json.dumps({'ok': False, 'error': 'permission',
                          'message': 'the guard unit uninstall is the installer\'s own call; a sudo caller is refused'}))
        return 1
    from frostline_forward_lease import guard_uninstall_units
    out = guard_uninstall_units()
    print(json.dumps(out))
    return 0 if out.get('ok') else 1


if __name__ == '__main__':
    sys.exit(main())
