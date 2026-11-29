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
    # A type's record is the Go core's (typedRecord): Python reads it, and its typed fingerprint must be the one Python's fold
    # and digest give.
    seed = case.get('seed') or None
    echo = None
    if seed:
        path.write_text(seed)
        value = core.fold_label(case['typed'])
        echo = [len(value), core.evidence_digest(value, case['seed_salt'])]
    nodes = case['nodes'] if case['known'] else None
    urandom, core.os.urandom = core.os.urandom, lambda n, salt=case['salt']: bytes.fromhex(salt)   # a record's new salt
    try:
        core.remember_action(session, nodes, carry_echo=True, target=case['target'], kind='tap')
    finally:
        core.os.urandom = urandom
    cases.append({'echo': echo, 'file': path.read_text(),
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
