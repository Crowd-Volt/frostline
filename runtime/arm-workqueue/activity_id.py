#!/usr/bin/env python3
"""Real public activity-ID trap, concurrent server-allocated ranges and count/copyout refusals."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('r',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('activity_id.c',),entrypoint='activity_id.py',private=r.LAB/'arm-workqueue',scope=__doc__))
