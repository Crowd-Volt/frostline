#!/usr/bin/env python3
"""Start the Frostline service-side CLI."""

import sys

import frostline_core

if __name__ == "__main__":
    frostline_core.main()
else:
    # Preserve the original import surface while callers move to the command modules.
    sys.modules[__name__] = frostline_core
