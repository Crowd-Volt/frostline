#!/usr/bin/env python3
"""Write read_cases.json: what the real read gate that `frostline look` and `frostline screenshot` apply
(frostline_users.code_read_denial, through frostline_core.live_session's require_read) answers each member of a fixture
team box for each device, with and without a session and from a Code Mode run, which service/authz.ReadDenial must
reproduce. Run: python3 -B gen_read_cases.py"""
import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[3] / 'stack' / 'tools'))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[3] / 'stack' / 'tools' / 'tests'))
sys.dont_write_bytecode = True
import frostline_users as U  # noqa: E402
from owner_store_fake import owner_store  # noqa: E402
from gen_users_cases import ADMINS, DEVICES, MEMBERS, OWNERS, UIDS, getpwnam, in_group  # noqa: E402

RUN_OWNERS = ['alice', 'bob', None]   # a session's run record: owned by alice, by bob, or with no owner record


def main():
    root = Path(tempfile.mkdtemp())
    store = owner_store()   # ownership lives in frostline-core's store: the fake stands in for it (held until the process ends)
    owners = store.__enter__()
    for dev, owner in OWNERS.items():
        (root / 'devices' / dev).mkdir(parents=True)
        owners.claim(root / 'devices' / dev, owner)
    runs = {}
    for owner in RUN_OWNERS:
        run = root / 'runs' / ('run-%s' % owner)
        run.mkdir(parents=True)
        if owner:
            owners.claim(run, owner)
        runs[owner] = str(run)
    cases = []
    with mock.patch.object(U, 'members', lambda: MEMBERS), mock.patch.object(U, 'in_group', in_group), \
            mock.patch.object(U, 'multi_user', lambda: True), mock.patch.object(U.pwd, 'getpwnam', getpwnam):
        for user in ['alice', 'bob', 'carol', 'bob.smith', 'd1']:
            with mock.patch.object(U, 'read_actor', lambda *_a, user=user, **_k: (user, False)):
                for device in DEVICES:
                    for owner_only in (False, True):
                        cases.append({'caller': user, 'device': device, 'owner_only': owner_only, 'session': False,
                                      'denial': U.code_read_denial(root, device, None, device, owner_only)})
                        for run_owner in RUN_OWNERS:
                            session = {'id': 'run-%s' % run_owner, 'run': runs[run_owner], 'state': 'ready', 'device': device}
                            cases.append({'caller': user, 'device': device, 'owner_only': owner_only, 'session': True,
                                          'run_owner': run_owner or '',
                                          'denial': U.code_read_denial(root, device, session, device, owner_only)})
    out = {'_doc': __doc__.split('\n')[0], 'uids': UIDS, 'admins': sorted(ADMINS), 'members': MEMBERS, 'owners': OWNERS,
           'cases': cases}
    (HERE / 'read_cases.json').write_text(json.dumps(out, sort_keys=True, separators=(',', ':')).replace('},{', '},\n{') + '\n')
    print(len(cases), 'cases')


main()
