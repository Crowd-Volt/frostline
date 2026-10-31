#!/usr/bin/env python3
"""Genuine workloop socket readiness in the app's measured kevent_id shape; no network/UI/Darwin-parity credit."""
import importlib.util
from pathlib import Path
import re
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 outcomes=[]
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  done=re.findall(rf'^workloop-fd-complete nonce={re.escape(nonce)} deliveries=(\d+) read-ready=1 dispatch-disabled=1 reenable=1 '
                  r'drained-quiet=1 write-ready=1 delete-quiet=1 conflict=(accepted|refused) arena=(untouched|refused) reuse=1$',out,re.MULTILINE)
  assert len(done)==1
  deliveries,conflict,arena=done[0]
  assert int(deliveries)==(7 if conflict=='accepted' else 6)
  assert out.count(f'workloop-fd-delivery nonce={nonce} ')==int(deliveries)
  assert f'workloop-fd-refused nonce={nonce} ' not in out
  outcomes.append({'deliveries':int(deliveries),'second_udata_note':conflict,'arena':arena})
 return {'executions':outcomes,'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_fd.c',),entrypoint='workloop_fd.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
