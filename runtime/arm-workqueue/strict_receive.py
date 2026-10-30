#!/usr/bin/env python3
"""Actual legacy strict receive, authenticated self-task BANK voucher and original reply-port enforcement; modern receive-only strict options remain unsupported."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('strict_receive.c',),entrypoint='strict_receive.py',private=r.LAB/'arm-workqueue',scope=__doc__))
