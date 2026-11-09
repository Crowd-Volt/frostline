#!/usr/bin/env python3
"""compare.py A.json B.json [C.json ...]: per-app usable/core across scoreboard runs (lab 4 turn 23). Flags flips."""
import json, sys
docs = [json.load(open(p)) for p in sys.argv[1:]]
names = []
for d in docs:
    for r in d['final']:
        if r['app'] not in names:
            names.append(r['app'])
def cell(r):
    if not r:
        return '-'
    u = 'U' if r['usable'] else 'x'
    c = {'pass': 'P', 'fail': 'F', 'gated': 'G' + ('p' if r.get('preview') == 'pass' else 'f' if r.get('preview') else ''), 'not-run': '-', 'no-flow': 'n'}.get(r['core'], r['core'])
    return '%s/%s' % (u, c)
print('| app | ' + ' | '.join(d['ts'] for d in docs) + ' | flip |')
print('|---|' + '---|' * (len(docs) + 1))
for n in names:
    rows = [{r['app']: r for r in d['final']}.get(n) for d in docs]
    cells = [cell(r) for r in rows]
    print('| %s | %s | %s |' % (n, ' | '.join(cells), 'FLIP' if len(set(cells)) > 1 else ''))
for d in docs:
    s = d['summary']
    print(d['ts'], 'usable %s/%s = %s%%' % (s['usable'], s['apps'], s['usable_pct']), 'core %s = %s%% (excl login %s%%, excl gated %s%%)' % (s['core_pass'], s['core_pct_all'], s['core_pct_excl_login_gated'], s['core_pct_excl_all_gated']), 'wall', d['wall_s'])
