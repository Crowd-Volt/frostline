#!/usr/bin/env python3
"""Real self-only proc unique info: registry lifetime, executable UUID, exact copyout and two separate process identities."""
import importlib.util
import re
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('r',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def distinct(records):
    ids=[int(re.search(r' uniqueid=(\d+)',row['stdout']).group(1)) for row in records]
    assert len(ids)==2 and len(set(ids))==2 and all(ids)
    return {'real_process_uniqueids':ids,'distinct':True,'scope':'One actual server registry; no host-global or Darwin identity parity claim.'}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('proc_identity.c',),entrypoint='proc_identity.py',private=r.LAB/'arm-workqueue',scope=__doc__,executions_per_server=2,verify_executions=distinct))
