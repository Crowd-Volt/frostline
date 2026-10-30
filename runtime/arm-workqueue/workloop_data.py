#!/usr/bin/env python3
"""Real Mach payloads in caller data arenas, residual bytes and non-consuming refusals."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_data.c',),entrypoint='workloop_data.py',private=r.LAB/'arm-workqueue',scope='Actual non-stack forward-growing receive arenas, original Mach copyout, atomic rearm+poll, real residual accounting and too-large/no-consumption; not stack-data or Darwin scheduling parity.'))
