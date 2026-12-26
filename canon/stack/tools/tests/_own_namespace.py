"""A user and mount namespace of a test's own, for the tests that make real mounts without being root."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_nsd as N  # noqa: E402


def enter_own_namespace() -> str:
    """Move this process (a forked child) into namespaces where it is root and from which no mount leaves: '' once it is there,
    else the reason for a skip. Ubuntu refuses an ordinary program at the second step: it gives the namespace and no right in it.
    """
    uid, gid = os.getuid(), os.getgid()
    try:
        os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS)
        Path("/proc/self/setgroups").write_text("deny")
        Path("/proc/self/uid_map").write_text(f"0 {uid} 1")
        Path("/proc/self/gid_map").write_text(f"0 {gid} 1")
        N.mount("none", "/", None, N.MS_REC | N.MS_PRIVATE)
    except OSError as e:
        return f"no user namespace here: {e}"
    return ""
