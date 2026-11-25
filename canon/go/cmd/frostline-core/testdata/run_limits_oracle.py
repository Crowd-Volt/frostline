"""frostline_runs.run_limits (no cache) on a fixture run, for the Go parity test. argv: TOOLS RUN APP_RUN FRAMES."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
sys.dont_write_bytecode = True
import frostline_runs as FRU  # noqa: E402

run, app, frames = sys.argv[2], sys.argv[3] or None, sys.argv[4] or None
print(json.dumps(FRU.run_limits(run, app, frames)))
