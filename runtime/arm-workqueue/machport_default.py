#!/usr/bin/env python3
"""Actual dispatch-shaped Mach receive flags and default-buffer copyout through kqueue."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('r',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('machport_default.c',),entrypoint='machport_default.py',private=r.LAB/'arm-workqueue',scope=__doc__))
