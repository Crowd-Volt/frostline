"""Temporary fixtures for tests that need a path beyond a single with block."""
import atexit
import tempfile


def scratch_dir(cleanup=atexit.register, **kwargs):
    """Use test cleanup for a case, or process exit for shared and script fixtures."""
    directory = tempfile.TemporaryDirectory(**kwargs)
    cleanup(directory.cleanup)
    return directory.name
