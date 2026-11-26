#!/usr/bin/env python3
"""Write status_cases.json: what the real `frostline status` (frostline_commands/status.py through frostline_core's
require_read) answers each member of a fixture team box for each device, with and without a session and from a Code Mode
run, which service/authz.StatusRead must reproduce. Run: python3 -B gen_status_cases.py"""
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parents[3] / 'stack' / 'tools'
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[3] / 'stack' / 'tools' / 'tests'))
os.environ['FROSTLINE_HOME'] = str(TOOLS.parents[1])
os.environ['FROSTLINE_STATE'] = tempfile.mkdtemp(prefix='fl-status-gate-')
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
from frostline_commands import status  # noqa: E402
from frostline_commands.host import Host  # noqa: E402
from owner_store_fake import owner_store  # noqa: E402
from gen_users_cases import ADMINS, DEVICES, MEMBERS, OWNERS, UIDS, getpwnam, in_group  # noqa: E402

U = F.USERS
RUN_OWNERS = ['alice', 'bob', None]   # a session's run record: owned by alice, by bob, or with no owner record


def answer(root, user, device, session, owner_only):
    with mock.patch.object(U, 'read_actor', lambda *_a, **_k: (user, False)), mock.patch.object(F, 'AGENT_ROOT', root), \
            mock.patch.object(F, 'DEVICE', device), mock.patch.object(F, 'RUN_OWNER_ONLY', owner_only), \
            mock.patch.object(F, 'MULTI', True), mock.patch.object(F, 'SOLO', False), \
            mock.patch.object(F, 'read_session', lambda: session), mock.patch.object(F, 'supervisor_alive', lambda _s: True):
        try:
            res = status.run(status.StatusArgs(), Host(vars(F), entry_file=F.CLI_FILE))
        except F.Fail as e:
            return ['denied', str(e.args[1] if len(e.args) > 1 else e)]
    return ['unclaimed' if 'session' not in res else 'full', None]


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
            mock.patch.object(U, 'multi_user', lambda: True), mock.patch.object(U.pwd, 'getpwnam', getpwnam), \
            mock.patch.object(F, 'killrun', lambda *_a, **_k: []):
        for user in ['alice', 'bob', 'carol', 'bob.smith', 'd1']:
            for device in DEVICES:
                for owner_only in (False, True):
                    cases.append({'caller': user, 'device': device, 'owner_only': owner_only, 'session': False,
                                  'answer': answer(root, user, device, None, owner_only)})
                    for run_owner in RUN_OWNERS:
                        session = {'id': 'run-%s' % run_owner, 'run': runs[run_owner], 'state': 'ready', 'device': device,
                                   'supervisor_pid': 1, 't_up': 0}
                        cases.append({'caller': user, 'device': device, 'owner_only': owner_only, 'session': True,
                                      'run_owner': run_owner or '', 'answer': answer(root, user, device, session, owner_only)})
    out = {'_doc': __doc__.split('\n')[0], 'uids': UIDS, 'admins': sorted(ADMINS), 'members': MEMBERS, 'owners': OWNERS,
           'cases': cases}
    (HERE / 'status_cases.json').write_text(json.dumps(out, sort_keys=True, separators=(',', ':')).replace('},{', '},\n{') + '\n')
    print(len(cases), 'cases')


main()
