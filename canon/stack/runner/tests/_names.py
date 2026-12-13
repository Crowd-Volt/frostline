"""The runner's directory names, from canon/stack/runner-names.json: the one place a test spells them."""
import json
from pathlib import Path

_NAMES = json.loads((Path(__file__).resolve().parents[2] / 'runner-names.json').read_text())
RUNNER_SRC_DIR = _NAMES['runner_source_dir']
STATE_RUN_DIR = _NAMES['state_run_dir']
LEGACY_STATE_DIR = _NAMES['legacy_state_dir']
RUNNER_PY = 'runtime/%s/run.py' % RUNNER_SRC_DIR   # the runner's source, relative to the repository root

# SEC-H2: run.py's anchored file helpers for the guest's write roots, for a test that lifts run.py functions by name (ast)
GUEST_HELPERS = frozenset({'_GDIR', 'guest_root', 'guest_dir', 'guest_parent', '_guest_temp', 'guest_write', 'guest_open', 'guest_read', 'guest_log',
                           'guest_sha', 'guest_names', 'GUEST_NAMES_MAX', 'gl_shader_names', 'guest_lines', 'GUEST_LINES_BUDGET', 'GUEST_LINES_CHUNK', 'GUEST_LINE_CAP',
                           'guest_unlink', 'guest_rmtree', 'guest_rename', 'guest_mkdir', 'guest_symlink', 'guest_copytree', '_guest_copy_meta',
                           'guest_lstat', 'prefix_identity'})


def guest_helper_ns():
    """the modules those helpers use, for the namespace the lifted functions run in"""
    import contextlib
    import errno
    import hashlib
    import os
    import secrets
    import shutil
    import stat
    return {'contextlib': contextlib, 'contextmanager': contextlib.contextmanager, 'ExitStack': contextlib.ExitStack, 'errno': errno,
            'hashlib': hashlib, 'os': os, 'secrets': secrets, 'shutil': shutil, 'stat': stat, 'Path': Path}
