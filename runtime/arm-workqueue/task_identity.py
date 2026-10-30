#!/usr/bin/env python3
"""Server-issued process registration generations, not Darwin audit/security parity."""
import importlib.util
from pathlib import Path
import re
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('cpu_query_runner',HERE.parent/'arm-cpu-query/probe.py')
runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)
def verify(executions):
    identities=[]
    for row in executions:
        hits=re.findall(r'^task-identity nonce=\S+ pid=(\d+) generation=(\d+) fields=',row['stdout'],re.M)
        assert len(hits)==1
        identities.append(tuple(map(int,hits[0])))
    assert len(identities)==2 and identities[0][0]!=identities[1][0]
    assert 0<identities[0][1]<identities[1][1]
    return {'server_lifetime_generations':identities,
            'scope':'Two distinct process registrations in one owned server, stable across threads; credentials/audit sessions/exec/fork/security parity unqualified'}
if __name__=='__main__':
    raise SystemExit(runner.main(here=HERE,sources=('task_identity.c',),entrypoint='task_identity.py',private=runner.LAB/'arm-workqueue',
        scope='Actual task_info audit-token PID and server-issued registration generation, stability, count/invalid-port refusals; no Darwin audit credentials/session/security parity',
        executions_per_server=2,verify_executions=verify))
