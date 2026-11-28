"""The Python tap's own run records, for the Go differential test (tap_records_oracle_test.go): the last-action file that
remember_action writes, fold_label over every code point, and to_display."""

import json
import os
import sys
import tempfile
from pathlib import Path

TOOLS = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(TOOLS))
os.environ['FROSTLINE_HOME'] = str(TOOLS.parents[1])
os.environ['FROSTLINE_STATE'] = tempfile.mkdtemp(prefix='fl-tap-records-oracle-')
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as core  # noqa: E402

request = json.load(sys.stdin)
cases = []
for case in request['cases']:
    run = tempfile.mkdtemp(prefix='run-', dir=os.environ['FROSTLINE_STATE'])
    session = {'run': run}
    path = core.action_evidence_path(session)
    seed = None
    if case.get('typed'):
        core.remember_action(session, [], case['typed'], salt=case['seed_salt'], kind='type')
        seed = path.read_text()
    nodes = case['nodes'] if case['known'] else None
    carried = bool(case.get('typed'))
    core.remember_action(session, nodes, carry_echo=True, target=case['target'], kind='tap', salt=None if carried else case['salt'])
    cases.append({'seed': seed, 'file': path.read_text(),
                  'display': list(core.to_display(case['orientation'], *case['target_at'], size=(402, 874)))})

folded = {}
for i in range(0x110000):
    if 0xD800 <= i < 0xE000:
        continue
    c = chr(i)
    out = core.fold_label(c)
    if out != c:
        folded[str(i)] = out
json.dump({'cases': cases, 'fold': folded}, sys.stdout)
