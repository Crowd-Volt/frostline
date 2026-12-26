"""`frostline gc` for the tests, on the state folder a test made. The published shared caches belong to the machine's own service: on one with
an install, a test that typed `gc --yes` asked it to delete them. Here it is never asked."""

import argparse
import os
import sys
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir

os.environ.setdefault("FROSTLINE_HOME", str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-gc-"))
with mock.patch.object(sys, "argv", ["frostline"]):  # both are read as it loads
    import frostline_core as F


def run_gc(args: argparse.Namespace) -> dict[str, Any]:
    """as the CLI dispatches it (specs.py: LazyHandler("host_reads", "gc"))"""
    import frostline_store
    from frostline_commands import host_reads

    with mock.patch.object(frostline_store, "ask_to_prune", lambda *_, **__: None):
        return host_reads.gc(args, F.CommandHost(vars(F), entry_file=F.CLI_FILE))
