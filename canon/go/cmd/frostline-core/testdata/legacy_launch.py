"""Run the Python up reservation phase against an isolated state tree."""
import argparse
import fcntl
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import frostline_core as core
from frostline_commands import up_effects

# The test's frostline-core (cmd/frostline-core main_test.go) records ownership: the claim goes over its socket.
core.USERS.CORE_SOCKET = os.environ["TEST_CORE_SOCKET"]
core.set_device("canary-core")
# Keep real device selection paths, locks and ownership writes. Stub the
# runtime-dependent preflight, cache and kit checks.
host = SimpleNamespace(
    DEVICE=core.DEVICE,
    STATE=core.STATE,
    R=core.R,
    CANON=core.CANON,
    RUNS=core.RUNS,
    LAUNCH_LOCK=core.LAUNCH_LOCK,
    HOST_LOCK=core.HOST_LOCK,
    BG_DEVICE=core.BG_DEVICE,
    LS_DEVICE=core.LS_DEVICE,
    MULTI=True,
    INSTALLED=True,
    GATED=False,
    CALLER="alice",
    _DEV_ARG=core.DEVICE,
    USERS=core.USERS,
    _ls_prep_wait=lambda *args, **kwargs: None,
    _bg_stop_recording=lambda: None,
    readahead_start=lambda args: None,
    read_session=lambda: None,
    clear_dead_session=lambda session: None,
    _member_cap_check=lambda device: None,
    capacity_check=lambda **kwargs: None,
    preflight=lambda: 1.0,
    _launch_lock=fcntl.flock,
    live_sessions=lambda: (),
    _run_up_preparation=lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="{}", stderr=""),
)
assert host.R == Path(sys.argv[1])
intent = SimpleNamespace(overlay_expected=None, deadline=time.monotonic() + 30)
reservation = up_effects.reserve_launch(argparse.Namespace(_locks=[]), host, intent)
os.close(reservation.lock_fd)
os.close(reservation.host_fd)
