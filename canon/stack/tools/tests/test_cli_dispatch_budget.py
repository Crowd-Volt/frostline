"""Deterministic import budget for the service CLI before handler entry."""

import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

from frostline_dispatch_probe import COMMANDS, environment, sample  # noqa: E402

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
    frostline_ui frostline_users functools genericpath gettext grp hashlib heapq io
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
    "screenshot": {"frostline_commands.observation"},
    "look": {"frostline_commands.observation"},
    "tap": {"frostline_commands.tap", "frostline_look", "frostline_runs"},
    "version": set(),
}


class DispatchBudget(unittest.TestCase):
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
