#!/usr/bin/env python3
"""frostline_client.py: the installed `frostline` command for any account. The code is frostline_client_main.py.

This file is only the entry point, kept small so that it costs nothing to compile on every call: the wrapper runs it as a
script with `python3 -B` (the kit is read-only and root's), and a script is compiled from source each time, as is every module
it imports. Before (MEASURED on a clean lab, 4.37.9.1 tools): 169 ms median for `--version`, of which about 55 ms was compiling
the client (25 ms) and its modules. Here the client and its modules are imported from a bytecode cache the caller owns:

    /var/tmp/frostline-pyc-UID/KEY/      exactly 0700 and UID's own at both levels (a folder anyone else made, one with any other
                                         mode, or a link, is not used); KEY names the kit's tools folder (inode and ctime: a
                                         new install or update is a new KEY, and the old KEYs are removed)

The cached files are checked-hash pycs: a file is used only if the hash of its source still matches, so a stale or swapped file
is recompiled and never run (the default timestamp pycs trust a size and a time). frostline_pyc.py has the cache (bin/frostline,
the service-side CLI, uses it too).

No cache, and the old behaviour, when FROSTLINE_NO_PYCACHE is set or the folder cannot be used safely (nothing is ever refused
because of it); when a folder that is there is not safe, one line on stderr says which and how to fix it, once (a marker in the
caller's own cache folder). `import frostline_client` (the tests, other tools) returns frostline_client_main itself.
"""
import os
import sys

if __name__ == '__main__':
    import frostline_pyc
    frostline_pyc.use(os.path.abspath(__file__))
    import frostline_client_main
    frostline_client_main.entry()
else:
    import frostline_client_main
    sys.modules[__name__] = frostline_client_main
