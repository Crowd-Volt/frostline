#!/usr/bin/env python3
"""Genuine workloop descriptor lifetime: simultaneous READ/WRITE, real send space, close detach and number reuse; no network/UI/Darwin-parity credit."""
import importlib.util
from pathlib import Path
import re
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 outcomes=[]
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert out.count(f'workloop-fd-lifetime-complete nonce={nonce} deliveries=4 simultaneous=1 write-space-reduced=1 '
                   'closed-quiet=1 reuse-fresh=1 closed-delete-enoent=1\n')==1
  assert out.count(f'workloop-fd-lifetime-delivery nonce={nonce} ')==4
  space=re.findall(rf'^workloop-fd-lifetime-space nonce={re.escape(nonce)} before=(\d+) after=(\d+) unread=(\d+)$',out,re.MULTILINE)
  assert len(space)==1 and int(space[0][1])<=int(space[0][0])-int(space[0][2])
  outcomes.append({'write_space_before':int(space[0][0]),'write_space_after':int(space[0][1])})
 return {'executions':outcomes,'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_fd_lifetime.c',),entrypoint='workloop_fd_lifetime.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
