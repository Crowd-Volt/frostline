"""Explicit owned output workspace; historical inputs always stay in the lab."""
import os
from pathlib import Path
import stat

LAB = Path('/home/user/work/ios-linux-lab')


def output_root():
    value = os.environ.get('ARM_RUNTIME_OUTPUT_ROOT')
    if value is None:
        return LAB
    p = Path(value)
    expected = Path('/dev/shm') / ('ios-linux-lab-' + str(os.getuid()))
    if p != expected or p.resolve() != expected:
        raise ValueError('unexpected runtime output root')
    st = p.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
        raise ValueError('runtime scratch root must be an owned private directory')
    return p


def redirect_private(private):
    private = Path(private).absolute()
    relative = private.relative_to(LAB)
    target = output_root() / relative
    if target.exists() and target.resolve() != target:
        raise ValueError('runtime output directory is a symlink')
    return target
