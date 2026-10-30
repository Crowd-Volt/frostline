#!/usr/bin/env python3
"""Real same-thread workqueue reuse across 512 callbacks; actual stack-pointer span bounded to 1024 bytes."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('r',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('stack_reuse.c',),entrypoint='stack_reuse.py',private=r.LAB/'arm-workqueue',scope=__doc__))
