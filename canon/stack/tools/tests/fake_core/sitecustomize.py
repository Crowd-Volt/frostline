"""A child process of a test that sets FL_FAKE_SESSIONS (and has this folder on PYTHONPATH) runs against the shared fake session store."""

import os
import sys

if os.environ.get("FL_FAKE_SESSIONS"):
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path[:0] = [os.path.dirname(here), here]
    import session_store_fake  # noqa: F401
