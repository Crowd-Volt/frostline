"""The runner's directory names, from canon/stack/runner-names.json: the one place a test spells them."""
import json
from pathlib import Path

_NAMES = json.loads((Path(__file__).resolve().parents[2] / 'runner-names.json').read_text())
RUNNER_SRC_DIR = _NAMES['runner_source_dir']
STATE_RUN_DIR = _NAMES['state_run_dir']
LEGACY_STATE_DIR = _NAMES['legacy_state_dir']
RUNNER_PY = 'runtime/%s/run.py' % RUNNER_SRC_DIR   # the runner's source, relative to the repository root
