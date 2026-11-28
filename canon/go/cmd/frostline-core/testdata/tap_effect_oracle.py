"""The Python tap's own answers about two screens, for the Go differential test (tap_effect_oracle_test.go)."""

import json
import os
import sys
import tempfile
from pathlib import Path

TOOLS = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(TOOLS))
os.environ['FROSTLINE_HOME'] = str(TOOLS.parents[1])
os.environ['FROSTLINE_STATE'] = tempfile.mkdtemp(prefix='fl-tap-effect-oracle-')
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as core  # noqa: E402

core.SS.read = lambda device: None  # no session record (the store is the core's: no socket in this oracle)

out = []
for case in json.load(sys.stdin):
    orientation, size = case["orientation"], (402, 874)
    before = core.nodes_to_interface(orientation, case["before"], size=size)
    after = core.nodes_to_interface(orientation, case["after"], size=size)
    moving = core.rect_to_interface(orientation, case["moving"], size=size)
    node, covered = core._point_target(before, case["x"], case["y"])
    out.append({
        "found": node is not None,
        "covered": bool(covered),
        "target": "" if node is None else node.get("label") or node.get("text") or node.get("cls") or "",
        "tree_changed": core._tree_signature(before) != core._tree_signature(after),
        "navigated_by": core.nav_changed(before, after, moving, min_label_changes=2) or "",
    })
json.dump(out, sys.stdout)
