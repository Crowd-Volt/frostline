"""The time page as the runner finds it: launch.py (prepare_run, make_time_page) makes the page and its .step control page on the
host before the device's tree starts, and run.py's TimePage only opens them. host_made(TimePage) gives the tests a TimePage that
has the host make them first, the same way."""
import importlib.util
import os
from pathlib import Path

_spec = importlib.util.spec_from_file_location('launch_for_time_pages', Path(__file__).resolve().parent.parent / 'launch.py')
LAUNCH = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(LAUNCH)


def make(path):
    """the page PATH and PATH.step, as launch.py makes them (a missing folder 0700; nothing made through a link)"""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return
    try:
        if not os.path.lexists(path):
            LAUNCH.make_time_page(fd, path.name)
    finally:
        os.close(fd)


def host_made(cls):
    class TimePage(cls):
        def __init__(self, path, *args, **kwargs):
            make(path)
            super().__init__(path, *args, **kwargs)

    return TimePage
