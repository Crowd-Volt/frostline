#!/usr/bin/env python3
"""Diagnostic only (not a gate): prints task_threads counts and the shim manager report after idle; no UI/Hermes credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_idle_diag.c',),entrypoint='workloop_idle_diag.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
