#!/usr/bin/env python3
"""Write read_oracle_cases.json: the second, independent oracle for the read gate of `frostline look` and `frostline screenshot`
(frostline_users.code_read_denial), written by the reviewer of #1447 (REVIEW-1447-r3). It differs from gen_read_cases.py in its
callers (members, an admin, the service and root), its devices (including no device named, which the top-level CLI resolves
to the caller's default device) and its runs. cmd/frostline-core's TestReadGatedMatchesTheReviewersOracle runs every case
through the real readGated wrapper.
Run: python3 -B gen_read_oracle.py PATH_TO_canon/stack/tools read_oracle_cases.json"""
import json, sys, tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, sys.argv[1] + '/tests')
import frostline_users as U
from owner_store_fake import owner_store

UIDS = {'alice': 2001, 'bob': 2002, 'carol': 2003, 'bob.smith': 2004, 'bob_smith': 2005, 'dave': 2006}
ADMINS = {'carol'}
MEMBERS = sorted(UIDS)
OWNERS = {'alicedev': 'alice', 'bob': 'bob', 'shared': 'carol', 'davebox': 'dave'}
DEVICES = ['alice', 'bob', 'carol', 'dave', 'alicedev', 'shared', 'davebox', 'free1', 'solo', 'bob-smith-2004', 'bob-smith-2005', 'bob-smith']
CALLERS = [('alice', False), ('bob', False), ('carol', False), ('dave', False), ('bob.smith', False), ('frostline', True), ('root', True)]
RUNS = ['alice', 'bob', 'carol', None]

def getpwnam(n):
    if n not in UIDS: raise KeyError(n)
    return SimpleNamespace(pw_uid=UIDS[n], pw_gid=UIDS[n])

root = Path(tempfile.mkdtemp())
store = owner_store()
owners = store.__enter__()   # ownership lives in frostline-core's store: the fake stands in for it
for d, o in OWNERS.items():
    (root/'devices'/d).mkdir(parents=True); owners.claim(root/'devices'/d, o)
runs = {}
for o in RUNS:
    r = root/'runs'/('r-%s' % o); r.mkdir(parents=True)
    if o: owners.claim(r, o)
    runs[o] = str(r)
cases = []
with mock.patch.object(U, 'members', lambda: MEMBERS), mock.patch.object(U, 'in_group', lambda u, g: g == U.ADMIN_GROUP and u in ADMINS), \
     mock.patch.object(U, 'multi_user', lambda: True), mock.patch.object(U.pwd, 'getpwnam', getpwnam):
    for who, svc in CALLERS:
        with mock.patch.object(U, 'read_actor', lambda *a, w=who, s=svc, **k: (w, s)):
            # "" = no device named: the top-level CLI resolves a team caller to default_device (frostline_core L4-0224); service -> solo
            for named in DEVICES + ['']:
                dev = named or ('solo' if svc else U.default_device(who))
                for oo in (False, True):
                    cases.append({'caller': who, 'service': svc, 'named': named, 'device': dev, 'owner_only': oo, 'session': False,
                                  'run_owner': '', 'denial': U.code_read_denial(root, dev, None, dev, oo)})
                    for ro in RUNS:
                        s = {'id': 'r-%s' % ro, 'run': runs[ro], 'state': 'ready', 'device': dev}
                        cases.append({'caller': who, 'service': svc, 'named': named, 'device': dev, 'owner_only': oo, 'session': True,
                                      'run_owner': ro or '', 'denial': U.code_read_denial(root, dev, s, dev, oo)})
json.dump({'uids': UIDS, 'admins': sorted(ADMINS), 'members': MEMBERS, 'owners': OWNERS, 'cases': cases}, open(sys.argv[2], 'w'))
print(len(cases), sum(c['denial'] is None for c in cases), 'allowed')
