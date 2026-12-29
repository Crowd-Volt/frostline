"""runtime/arm-display/launcher.c makes one folder for the Unix sockets that iOS's jobs declare. Such a path is bound by the kernel of the host,
below the device's own prefix, in 107 bytes. iOS 27.2's testmanagerd ends at once when one of its two is refused, and no UI test begins."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
# MEASURED: a device's prefix on an installed kit (runner/run.sh's NS, launch.py's short folder), and the sockets of testmanagerd's plist
PREFIX = "/var/lib/frostline/dn-0123abcd/p"
SOCKETS = (
    "com.apple.testmanagerd.unix-domain.socket",
    "com.apple.testmanagerd.remote-automation.uds",
)


class JobSocketPath(unittest.TestCase):
    def test_every_socket_of_the_test_daemon_fits_into_the_hosts_107_bytes(
        self,
    ) -> None:
        source = (ROOT / "runtime/arm-display/launcher.c").read_text()
        folder = re.search(r'sizeof\(d\),"%s/([^"/]+)",bases\[b\]\)', source)
        assert folder is not None, "launcher.c makes the folder in another way"
        for name in SOCKETS:
            path = f"{PREFIX}/private/tmp/{folder[1]}/{name}"
            self.assertLessEqual(len(path), 107, path)


if __name__ == "__main__":
    unittest.main()
