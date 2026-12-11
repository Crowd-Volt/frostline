"""The Python `back` verb's own answers about two screens, for the Go differential test (back_oracle_test.go)."""

import json
import os
import sys
import tempfile
from pathlib import Path

TOOLS = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(TOOLS))
os.environ['FROSTLINE_HOME'] = str(TOOLS.parents[1])
os.environ['FROSTLINE_STATE'] = tempfile.mkdtemp(prefix='fl-back-oracle-')
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as core  # noqa: E402

core.SS.read = lambda device: None  # no session record (the store is the core's: no socket in this oracle)

out = []
for case in json.load(sys.stdin):
    # `back` reads the tree in display points, as the observer wrote it
    hits, kind = core.back_nodes(case['before'])
    hit = hits[-1] if hits else None
    edge, _ = core.back_edge(case['orientation'], size=(402, 874))
    _, points = core.back_edge(case['orientation'], size=(402, 874))
    out.append({
        'kind': kind or '',
        'label': '' if hit is None else core._name(hit),
        'cls': '' if hit is None else hit.get('cls') or '',
        'center': None if hit is None else [float(v) for v in hit['c']],
        'changed_by': core.nav_changed(case['before'], case['after']) or '',
        'edge': [float(v) for v in edge],
        'drag': [float(v) for v in points],
        'targets': [[k, core._name(n), n.get('cls') or '', float(n['c'][0]), float(n['c'][1])] for n, k in core.back_targets(case['before'])],
    })
json.dump(out, sys.stdout)
