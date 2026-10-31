#!/usr/bin/env python3
"""Checked import/export bounds only; no shared-replacement, renderer or app qualification."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
NAMES=('wrapped-offset-refused','zero-length-refused','overflow-mask-refused',
       'export-rounding-overflow-refused','valid-nonzero-offset-alias','valid-final-byte-alias')


def verify(executions):
    for row in executions:
        nonce=row['nonce'];lines=row['stdout'].splitlines()
        assert row['exit']==0
        assert lines.count(f'memory-bounds-complete nonce={nonce} checks=6 failures=0')==1
        observed=[line for line in lines if line.startswith('memory-bounds-check ')]
        assert len(observed)==6
        for name,line in zip(NAMES,observed):
            assert line.startswith(f'memory-bounds-check nonce={nonce} name={name} passed=1 kr=')
    return {'executions':len(executions),'scope':__doc__}


if __name__=='__main__':
    s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py')
    r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
    raise SystemExit(r.main(here=HERE,sources=('memory_entry_bounds.c',),
        entrypoint='memory_entry_bounds.py',private=r.LAB/'arm-workqueue',
        scope=__doc__,verify_executions=verify))
