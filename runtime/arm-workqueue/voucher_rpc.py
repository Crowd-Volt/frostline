#!/usr/bin/env python3
"""Diagnose the real existing voucher MIG consumers; no fast-trap or UIKit credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('cpu_query_runner',HERE.parent/'arm-cpu-query/probe.py')
runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)
if __name__=='__main__':
    raise SystemExit(runner.main(here=HERE,sources=('voucher_rpc.c',),entrypoint='voucher_rpc.py',private=runner.LAB/'arm-workqueue',
        scope='Existing real voucher MIG consumers: captured BANK_CREATE, nonce USER_DATA create/extract, actual send rights; diagnostic only, no fast-trap/UIKit/voucher inheritance/accounting/security parity'))
