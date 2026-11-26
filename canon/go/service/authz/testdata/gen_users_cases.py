#!/usr/bin/env python3
"""Write users_cases.json: frostline_users.device_check, read_denial, setup_check and hidden_check answers over a fixture
team box, which service/authz must reproduce (or leave Undecided where the answer depends on a live session).
Run: python3 -B gen_users_cases.py"""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[3] / 'stack' / 'tools'))
sys.path.insert(0, str(HERE.parents[3] / 'stack' / 'tools' / 'tests'))
import frostline_users as U  # noqa: E402
from owner_store_fake import owner_store  # noqa: E402

UIDS = {'alice': 1001, 'bob': 1002, 'carol': 1003, 'bob.smith': 1004, 'bob_smith': 1005, 'd1': 1006, 'Bgcache': 1007}
ADMINS = {'carol'}
MEMBERS = sorted(UIDS)
OWNERS = {'alice': 'alice', 'shared1': 'carol', 'd1': 'bob', 'd12': 'alice', 'a-xyz': 'bob', 'bob': 'alice',
          'u-d1': 'd1'}
DEVICES = ['alice', 'bob', 'carol', 'd1', 'd12', 'd3', 'bgcache', 'shared1', 'free1', 'flb-u1001', 'flb-u1002', 'a-xyz',
           'a-new', 'bob-smith-1004', 'bob-smith-1005', 'bob-smith', 'u-d1', 'u-Bgcache', 'u1001-a', 'u1002-a', 'u1003-a']
CMDS = [('up', None), ('down', None), ('tap', None), ('forward', None), ('data', 'list'), ('data', 'clear'),
        ('relaunch', None), ('devices', None), ('add', None), ('look', None), ('_supervise', None), ('screenshot', None),
        ('logs', None)]


def getpwnam(name):
    if name not in UIDS:
        raise KeyError(name)
    return SimpleNamespace(pw_uid=UIDS[name], pw_gid=UIDS[name])


def in_group(user, name):
    return name == U.ADMIN_GROUP and user in ADMINS


def main():
    root = Path(tempfile.mkdtemp())
    store = owner_store()   # ownership lives in frostline-core's store: the fake stands in for it (held until the process ends)
    owners = store.__enter__()
    for dev, owner in OWNERS.items():
        (root / 'devices' / dev).mkdir(parents=True)
        owners.claim(root / 'devices' / dev, owner)
    cases = []
    with mock.patch.object(U, 'members', lambda: MEMBERS), mock.patch.object(U, 'in_group', in_group), \
            mock.patch.object(U, 'multi_user', lambda: True), mock.patch.object(U.pwd, 'getpwnam', getpwnam):
        for user in ['alice', 'bob', 'carol', 'bob.smith', 'd1']:
            for cmd, sub in CMDS:
                for dev in DEVICES:
                    for force in (False, True):
                        devdir = root / 'devices' / dev
                        answers = [U.device_check(cmd, dev, devdir, user, live, force, sub=sub) for live in (False, True)]
                        cases.append({'kind': 'device', 'caller': user, 'verb': cmd, 'sub': sub or '', 'device': dev,
                                      'force': force, 'idle': answers[0], 'live': answers[1]})
            for dev in DEVICES:
                with mock.patch.object(U, 'read_actor', lambda: (user, False)):
                    cases.append({'kind': 'read', 'caller': user, 'device': dev,
                                  'denial': U.read_denial(root, dev, None)})
            for cmd, args in [('setup', []), ('setup', ['--status']), ('setup', ['--json']), ('setup', ['--status', '--json']),
                              ('setup', ['--derive']), ('update', ['--list']), ('update', ['--to', 'x']),
                              ('update', ['--list=1'])]:
                cases.append({'kind': 'setup', 'caller': user, 'verb': cmd, 'flags': args,
                              'denial': U.setup_check(cmd, args, user)})
            for cmd in ['_shot', '_scrub', '_supervise', '_views-gc', 'prewarm', 'ls-prep', 'tap']:
                cases.append({'kind': 'hidden', 'caller': user, 'verb': cmd, 'denial': U.hidden_check(cmd, user)})
            cases.append({'kind': 'default', 'caller': user, 'device_name': U.default_device(user)})
    for name in ['alice', 'Bob.Smith', 'd1', 'bgcache', 'auto', 'a' * 30, '...', 'x--y', 'AUTO', 't12', 'é', 'ab-cd-ef-gh-ij-kl-m']:
        cases.append({'kind': 'fold', 'caller': name, 'device_name': U.fold(name)})
    out = {'_doc': __doc__.split('\n')[0], 'uids': UIDS, 'admins': sorted(ADMINS), 'members': MEMBERS, 'owners': OWNERS,
           'cases': cases}
    (HERE / 'users_cases.json').write_text(json.dumps(out, sort_keys=True, separators=(',', ':')).replace('},{', '},\n{') + '\n')
    print(len(cases), 'cases')


if __name__ == '__main__':
    main()
