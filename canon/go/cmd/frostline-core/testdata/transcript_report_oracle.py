"""The kit's own readers of a run's transcript, for transcript_linux_test.go. Run with -I.

argv: TOOLS RUN OUT. Writes one row through frostline_core.emit, as a Python verb does, then prints what `run show` counts."""
import contextlib
import io
import json
import os
import sys
from pathlib import Path

tools, run, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
sys.path.insert(0, tools)
sys.argv = ['frostline']
import frostline_core as core  # noqa: E402
import frostline_runs  # noqa: E402

# the session record lives in the core's store: stand in for it (this oracle has no core socket)
core.SS.read = lambda device: {'run': str(run), 'state': 'ready'}
core.SS.list_all = lambda: {}
core.CALL['argv'] = ['ui-tree', '--all']
with contextlib.redirect_stdout(io.StringIO()):
    core.emit({'ok': True, 'cmd': 'ui-tree', 'nodes': []})

print(json.dumps({'calls': frostline_runs._calls(run)}))
