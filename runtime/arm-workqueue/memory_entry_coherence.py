#!/usr/bin/env python3
"""Memory entry coherence: whole and tail shared replacement of an exported range either aliases the replacement or is refused, keeping the old alias; export of an untracked MAP_SHARED range is refused leaving its aliases coherent; no UI/CA credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  for case in ('whole','tail','untracked'):assert out.count(f'memory-coherence-case nonce={nonce} case={case} code=0 ')==1
  assert out.count(f'memory-coherence-complete nonce={nonce} cases=3 failures=0\n')==1
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('memory_entry_coherence.c',),entrypoint='memory_entry_coherence.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
