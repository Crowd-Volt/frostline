"""The kit's own readers of a run's transcript, for transcript_linux_test.go. Run with -I.

argv: TOOLS RUN OUT. Writes one row through frostline_core.emit, as a Python verb does, then prints what `run show` counts
and the agent-calls.jsonl that `frostline report` puts in its bundle."""
import contextlib
import io
import json
import os
import sys
import tarfile
from pathlib import Path

tools, run, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
sys.path.insert(0, tools)
sys.argv = ['frostline']
import frostline_core as core  # noqa: E402
import frostline_report  # noqa: E402
import frostline_runs  # noqa: E402

session = out / 'python-session.json'
session.write_text(json.dumps({'run': str(run), 'state': 'ready'}))
core.SESSION = session
core.CALL['argv'] = ['ui-tree', '--all']
with contextlib.redirect_stdout(io.StringIO()):
    core.emit({'ok': True, 'cmd': 'ui-tree', 'nodes': []})

built = frostline_report.build_report(run, out)
bundle = next(out.glob('frostline-report-*.tar.gz'), None)
assert bundle, built
with tarfile.open(bundle) as archive:
    name = next(n for n in archive.getnames() if n.endswith('run/agent-calls.jsonl'))
    carried = archive.extractfile(name).read().decode()
print(json.dumps({'calls': frostline_runs._calls(run), 'report': carried}))
