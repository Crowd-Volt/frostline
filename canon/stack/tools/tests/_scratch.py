"""Temporary fixtures for tests that need a path beyond a single with block."""
import atexit
import os
import tempfile

os.environ.setdefault('FROSTLINE_STRICT_ERRORS', '1')   # every test that reaches an error path runs it through the strict gate (frostline_errors.check_result)


def scratch_dir(cleanup=atexit.register, **kwargs):
    """Use test cleanup for a case, or process exit for shared and script fixtures."""
    directory = tempfile.TemporaryDirectory(**kwargs)
    cleanup(directory.cleanup)
    return directory.name
