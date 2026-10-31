#!/usr/bin/env python3
"""Per-thread override identity: gettid without a settid identity fails with ESRCH and stores nothing, including when the variadic call reads its pointers from the caller's stack and on a second thread; no settid parity, UI or JS credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  for shape in ('direct','stack','thread'):
   assert out.count(f'gettid-identity nonce={nonce} shape={shape} result=-1 errno=3 uid=0x5a5a5a5a gid=0x5a5a5a5a\n')==1
  assert out.count(f'gettid-identity-complete nonce={nonce} cases=3 esrch=3 stores=0\n')==1
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('gettid_identity.c',),entrypoint='gettid_identity.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
