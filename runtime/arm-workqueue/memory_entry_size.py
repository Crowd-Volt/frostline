#!/usr/bin/env python3
"""Mach memory entries (XNU entry size at the task's vm_page_size): a share-mode entry of a page-offset range maps at a new address that aliases the source both ways, and an entry made after the same address is freed and allocated again names the new pages; no UI/CA credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert out.count(f'memory-entry-size-alias nonce={nonce} offset=4656 length=9029 both-ways=1\n')==1
  assert out.count(f'memory-entry-size-complete nonce={nonce} cases=3 reused-address-fresh=1\n')==1
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('memory_entry_size.c',),entrypoint='memory_entry_size.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
