"""For each command line on stdin (one JSON list per line, as the legacy adapter runs the CLI), print what the real
frostline_core sees: its device scan, its run-owner mark, and the parsed arguments. One fresh interpreter per line, since
frostline_core reads sys.argv at import."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

TOOLS = Path(__file__).resolve().parents[3] / "stack/tools"
PROBE = r'''
import json, sys
sys.argv = ["frostline.py", *json.loads(sys.argv[1])]
sys.path.insert(0, sys.argv.pop(1) if False else %r)
import frostline_core as core
ns = core.parser().parse_args(core.ARGV)
print(json.dumps({"device": core._DEV_ARG, "run_owner_only": bool(core.RUN_OWNER_ONLY),
                  "solo": bool(core.SOLO), "gflags": dict(core.GFLAGS),
                  "args": {k: v for k, v in vars(ns).items() if isinstance(v, (str, int, float, bool, type(None), list))}}))
'''


def main():
    with tempfile.TemporaryDirectory() as state:
        env = dict(os.environ, FROSTLINE_HOME=str(TOOLS.parent), FROSTLINE_STATE=state)
        env.pop("FROSTLINE_DEVICE", None)
        for line in sys.stdin:
            argv = json.loads(line)
            out = subprocess.run([sys.executable, "-B", "-c", PROBE % str(TOOLS), json.dumps(argv)], env=env,
                                 capture_output=True, text=True, check=False)
            print(out.stdout.strip() if out.returncode == 0 else json.dumps({"error": out.stderr[-400:]}), flush=True)


main()
