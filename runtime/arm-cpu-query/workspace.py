"""Explicit owned output workspace; historical inputs always stay in the lab."""
import os
from pathlib import Path
import stat

LAB = Path(os.path.expanduser('~/work/ios-linux-lab'))   # the running account's lab work tree (<LAB_WORK>, as hello.py resolves it); run.py's rule


def _private_roots():
    name = 'ios-linux-lab-' + str(os.getuid())
    return (Path('/dev/shm') / name, Path('/run/user') / str(os.getuid()) / name, Path('/run') / name)


def _checked_private_root(p):
    if p not in _private_roots() or p.resolve() != p:
        raise ValueError('unexpected runtime output root')
    st = p.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
        raise ValueError('runtime scratch root must be an owned private directory')
    return p


def allowed_roots():
    """Known input/output namespaces, each private memory root checked before use."""
    return (LAB, *(_checked_private_root(p) for p in _private_roots() if p.exists()))


def output_root():
    value = os.environ.get('ARM_RUNTIME_OUTPUT_ROOT')
    return LAB if value is None else _checked_private_root(Path(value))


def redirect_private(private):
    private = Path(private).absolute()
    relative = private.relative_to(LAB)
    target = output_root() / relative
    if target.exists() and target.resolve() != target:
        raise ValueError('runtime output directory is a symlink')
    return target
