#!/usr/bin/env python3
"""Final synchronous-reference reclamation only; no UI, JS, renderer or full parity credit.

Source candidate: install beside arm-workqueue's frozen executor layout before
running. No native execution has been performed by its author.
"""
import importlib.util
from pathlib import Path

HERE=Path(__file__).resolve().parent


def verify(executions):
    for row in executions:
        nonce=row['nonce'];lines=row['stdout'].splitlines()
        expected=[
            f'sync-reclaim-phase nonce={nonce} phase=prewoken distinct=1100 completed=1',
            f'sync-reclaim-phase nonce={nonce} phase=blocked deleted-waiter-returned=1 completed=1',
            f'sync-reclaim-phase nonce={nonce} phase=capacity simultaneously-retained=1024 deleted=1024 completed=1',
            f'sync-reclaim-complete nonce={nonce} prewoken=1100 blocked=1 capacity=1024 callbacks=0',
        ]
        assert row['exit']==0
        assert all(lines.count(marker)==1 for marker in expected)
        positions=[lines.index(marker) for marker in expected]
        assert positions==sorted(positions)
        assert not any(line.startswith('sync-reclaim-refusal ') for line in lines)
    return {'executions':len(executions),'scope':__doc__}


if __name__=='__main__':
    path=HERE.parent/'arm-cpu-query/probe.py'
    s=importlib.util.spec_from_file_location('runner',path)
    r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
    raise SystemExit(r.main(here=HERE,sources=('workloop_sync_reclaim.c',),
        entrypoint='workloop_sync_reclaim.py',private=r.LAB/'arm-workqueue',
        scope=__doc__,verify_executions=verify))
