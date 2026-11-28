"""Deterministic import budget for the service CLI before handler entry."""

import errno
import os
import select
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import frostline_dispatch_probe as PROBE  # noqa: E402
from frostline_dispatch_probe import COMMANDS, environment, sample  # noqa: E402

# no core runs under test: the probe's process gets a store that is empty (every session read answers "none")
NO_CORE_PROGRAM = PROBE.PROGRAM.replace(
    "import frostline\nsys.setprofile",
    "import frostline\nimport frostline_users\nfrostline_users.core_call = lambda *a, **k: {}\nsys.setprofile",
)

# Interpreter and stdlib dependencies of the core, plus the CLI's shared state,
# configuration, output, guard, and access policy. A new dependency needs review.
COMMON = frozenset(
    """
    __future__ __main__ _abc _blake2 _bz2 _codecs _collections _collections_abc
    _compression _frozen_importlib _frozen_importlib_external _functools _hashlib _heapq
    _imp _io _json _locale _lzma _operator _posixsubprocess _signal _sre _stat _struct
    _thread _typing _warnings _weakref _weakrefset abc argparse base64 binascii builtins
    bz2 codecs collections collections.abc contextlib copyreg difflib encodings
    encodings.aliases encodings.utf_8 enum errno fcntl fnmatch frostline frostline_cliux
    frostline_commands frostline_commands.defaults frostline_commands.host
    frostline_config frostline_core frostline_demand frostline_devices frostline_errors
    frostline_frame frostline_guard frostline_human frostline_maestro frostline_markers
    frostline_open_url frostline_posture frostline_project frostline_type_secret
    frostline_sessions frostline_ui frostline_users functools genericpath gettext grp hashlib heapq io
    ipaddress itertools json json.decoder json.encoder json.scanner keyword locale lzma
    marshal math ntpath operator os os.path pathlib posix posixpath pwd re re._casefix
    re._compiler re._constants re._parser reprlib select selectors shlex shutil signal
    stat struct subprocess sys threading time types typing typing.io typing.re unicodedata
    urllib urllib.parse warnings zipimport zlib
""".split()
)

# argparse grammar and its command declarations. The dataclass implementation
# brings inspect and the Python source/token helpers in with it.
PARSED = frozenset(
    """
    _ast _opcode _tokenize ast copy dataclasses dis frostline_commands.interactive_specs
    frostline_commands.schema frostline_parser importlib importlib._bootstrap
    importlib._bootstrap_external importlib.machinery inspect linecache opcode token
    tokenize weakref
""".split()
)

HANDLER = {
    "tap": {"frostline_commands.tap", "frostline_look", "frostline_runs"},
    "version": set(),
}


class DispatchBudget(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(unittest.mock.patch.object(PROBE, "PROGRAM", NO_CORE_PROGRAM))

    def test_fresh_process_import_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            for command in COMMANDS:
                with self.subTest(command=command):
                    _, modules = sample(
                        sys.executable,
                        str(TOOLS / "frostline.py"),
                        command,
                        environment(state),
                        flags=("-I", "-S"),
                    )
                    declarations = PARSED if command != "version" else frozenset()
                    unexpected = modules - COMMON - declarations - HANDLER[command]
                    self.assertFalse(
                        unexpected,
                        f"Unexpected imports before {command}: {sorted(unexpected)}",
                    )

    @unittest.skipIf(
        os.geteuid() == 0, "root may bypass proc-root restrictions with CAP_SYS_PTRACE"
    )
    def test_legacy_main_disables_same_uid_proc_root_access(self) -> None:
        child = """
import sys
import frostline_core as core
def parked(_argv):
    print("ready", flush=True)
    sys.stdin.read()
    raise SystemExit(0)
core.G.detach_stdin = parked
core.main()
"""
        with tempfile.TemporaryDirectory() as state:
            for protected in (False, True):
                with self.subTest(protected=protected):
                    env = environment(state)
                    env["PYTHONPATH"] = str(TOOLS)
                    env["FROSTLINE_CORE_NONDUMPABLE"] = str(int(protected))
                    with subprocess.Popen(
                        [sys.executable, "-B", "-c", child],
                        env=env,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                    ) as proc:
                        assert proc.stdin is not None and proc.stdout is not None
                        try:
                            ready, _, _ = select.select([proc.stdout], [], [], 10)
                            self.assertTrue(
                                ready, "legacy child did not reach dispatch"
                            )
                            self.assertEqual(proc.stdout.readline(), b"ready\n")
                            root = f"/proc/{proc.pid}/root"
                            if protected:
                                with self.assertRaises(PermissionError) as caught:
                                    os.readlink(root)
                                self.assertEqual(caught.exception.errno, errno.EACCES)
                            else:
                                os.readlink(root)
                        finally:
                            proc.stdin.close()
                            proc.wait(timeout=10)

    @unittest.skipIf(
        os.geteuid() == 0, "root may bypass proc-root restrictions with CAP_SYS_PTRACE"
    )
    def test_helpers_disable_same_uid_proc_root_access_at_startup(self) -> None:
        child = """
import builtins
import runpy
import sys

path, boundary = sys.argv[1:]
import_module = builtins.__import__

def parked(name, *args, **kwargs):
    if name == boundary:
        print("ready", flush=True)
        sys.stdin.read()
        raise SystemExit(0)
    return import_module(name, *args, **kwargs)

builtins.__import__ = parked
runpy.run_path(path, run_name="__main__")
"""
        for script, boundary in (
            ("monitor.py", "frostline_config"),
            ("appdata.py", "frostline_cow"),
        ):
            with self.subTest(script=script), tempfile.TemporaryDirectory() as state:
                env = environment(state)
                env["PYTHONPATH"] = str(TOOLS)
                with subprocess.Popen(
                    [sys.executable, "-B", "-c", child, str(TOOLS / script), boundary],
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                ) as proc:
                    assert proc.stdin is not None and proc.stdout is not None
                    try:
                        ready, _, _ = select.select([proc.stdout], [], [], 10)
                        self.assertTrue(
                            ready, "helper child did not reach startup boundary"
                        )
                        self.assertEqual(proc.stdout.readline(), b"ready\n")
                        with self.assertRaises(PermissionError) as caught:
                            os.readlink(f"/proc/{proc.pid}/root")
                        self.assertEqual(caught.exception.errno, errno.EACCES)
                    finally:
                        proc.stdin.close()
                        proc.wait(timeout=10)
