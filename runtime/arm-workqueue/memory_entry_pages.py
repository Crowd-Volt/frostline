#!/usr/bin/env python3
"""Memory entry page granularity, measured: the task's reported page sizes, source alignment, and the entry size returned for two lengths beside XNU's rule at 4KiB and at vm_page_size; asserts only aliasing, no page model; no UI/CA credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert out.count(f'memory-entry-pages-task nonce={nonce} ')==1
  assert out.count(f'memory-entry-pages nonce={nonce} ')==2 and out.count(f'memory-entry-pages-map nonce={nonce} ')==2
  assert out.count(f'memory-entry-pages-complete nonce={nonce} cases=2 aliased=1 page-model-asserted=0\n')==1
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('memory_entry_pages.c',),entrypoint='memory_entry_pages.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
