#!/usr/bin/env python3
"""Actual libdispatch Mach receive-source events and nonce payloads on real workers."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('r',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('mach_dispatch.c',),entrypoint='mach_dispatch.py',private=r.LAB/'arm-workqueue',scope=__doc__))
