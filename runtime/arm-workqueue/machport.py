#!/usr/bin/env python3
"""Actual Mach receive queue notifications and nonce payload delivery through kqueue."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('r',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('machport.c',),entrypoint='machport.py',private=r.LAB/'arm-workqueue',scope=__doc__))
