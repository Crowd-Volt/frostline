#!/usr/bin/env python3
"""Exercise actual blocked native workloop waiters, state isolation and refusals."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_sync.c',),entrypoint='workloop_sync.py',private=r.LAB/'arm-workqueue',scope='Bounded actual workloop sync-note native sleep/wake, persistent pre-wake, deletion, thread identity, cross-workloop isolation and debounce/refusals. Not owner discovery, IPC handoff or Darwin QoS/turnstile parity.'))
