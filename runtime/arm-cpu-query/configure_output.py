#!/usr/bin/env python3
"""Run the pinned configure function with only its new build directory relocated."""
import argparse
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import types

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('workspace', HERE / 'workspace.py')
workspace = importlib.util.module_from_spec(spec)
spec.loader.exec_module(workspace)


def configure(bootstrap, expected, private, label, source_label, physical):
    assert hashlib.sha256(bootstrap.read_bytes()).hexdigest() == expected
    assert re.fullmatch(r'[A-Za-z0-9_-]+', label)
    assert source_label is None or re.fullmatch(r'[A-Za-z0-9_-]+', source_label)
    assert private == workspace.output_root() / 'arm-workqueue' or private == workspace.output_root() / 'arm-cpu-query'
    assert physical in [root / private.name / 'build' / label for root in workspace.allowed_roots() if root != workspace.output_root() and root != workspace.LAB]
    logical = private / 'build' / label
    assert not logical.exists() and not logical.is_symlink()
    assert not physical.exists() and not physical.is_symlink()
    assert physical.parent.resolve() == physical.parent
    spec = importlib.util.spec_from_file_location('pinned_core_build', bootstrap)
    frozen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(frozen)
    frozen.PRIVATE = str(private)
    path_api = types.SimpleNamespace(**vars(os.path))
    path_api.join = lambda *parts: str(physical) if os.path.join(*parts) == str(logical) else os.path.join(*parts)
    os_api = types.SimpleNamespace(**vars(os))
    os_api.path = path_api
    globals_ = dict(frozen.step_configure.__globals__, os=os_api)
    function = types.FunctionType(frozen.step_configure.__code__, globals_)
    assert function.__code__ is frozen.step_configure.__code__
    result = function(argparse.Namespace(label=label, source_label=source_label, with_deps=False))
    assert result == 0 and (physical / 'build.ninja').is_file(), 'configure did not produce its actual Ninja recipe'
    return result


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--bootstrap', type=Path, required=True)
    p.add_argument('--bootstrap-sha256', required=True)
    p.add_argument('--private', type=Path, required=True)
    p.add_argument('--label', required=True)
    p.add_argument('--source-label')
    p.add_argument('--physical', type=Path, required=True)
    a = p.parse_args()
    raise SystemExit(configure(a.bootstrap, a.bootstrap_sha256, a.private, a.label, a.source_label, a.physical))
