"""Temporary fixtures for tests that need a path beyond a single with block."""
import atexit
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault('FROSTLINE_STRICT_ERRORS', '1')   # every test that reaches an error path runs it through the strict gate (frostline_errors.check_result)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import session_store_fake  # noqa: E402,F401  (every test that makes scratch folders runs against the fake session store)


def scratch_dir(cleanup=atexit.register, **kwargs):
    """Use test cleanup for a case, or process exit for shared and script fixtures."""
    directory = tempfile.TemporaryDirectory(**kwargs)
    cleanup(directory.cleanup)
    return directory.name


SYSTEM_TMP = tempfile.gettempdir()   # outside every run folder, also after run_folder_tmp()


def run_folder_tmp() -> str:
    """Make this process's (and its children's) temp folders a device run folder (.../demoapp-launch/r/<id>/), the layout
    of every device: guest files below it are opened beneath it, as in production. A device path below no state root and
    no run folder is refused (frostline_runs), so fixtures built in a bare temp folder would read as refused."""
    if tempfile.gettempdir() != SYSTEM_TMP:
        return tempfile.gettempdir()   # already made
    base = Path(tempfile.mkdtemp(prefix='fl-tests-')) / 'demoapp-launch' / 'r' / 'tests'
    base.mkdir(parents=True)
    atexit.register(shutil.rmtree, base.parents[2], True)
    tempfile.tempdir = os.environ['TMPDIR'] = str(base)
    return str(base)


GIVE_AWAY_SKIP = 'needs root or passwordless sudo to give a file another owner'


def can_give_away() -> bool:
    """whether give_away works here: root, or passwordless sudo"""
    return os.geteuid() == 0 or subprocess.run(['sudo', '-n', 'true'], capture_output=True).returncode == 0


def give_away(path: str | os.PathLike[str]) -> None:
    """PATH to another owner (uid and gid 65534), as root or through passwordless sudo"""
    if os.geteuid() == 0:
        os.chown(path, 65534, 65534)
    else:
        subprocess.run(['sudo', '-n', 'chown', '65534:65534', os.fspath(path)], check=True, capture_output=True)
