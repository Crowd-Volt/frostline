#!/usr/bin/env python3
"""Real Mach timer-leeway dispatch, delivery and coalesced-deadline cancellation control.

This is a bounded trap/RPC discriminator. Scheduling and coalescing parity are
not established by a green result; arguments must also match the pinned source.
"""
import importlib.util
import re
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('r',HERE.parent/'arm-cpu-query/probe.py')
r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
    for row in executions:
        out=row['stdout'];nonce=row['nonce']
        assert out.count(f'leeway-complete nonce={nonce}')==1
        assert 'arm93=1 arm95_normal=1 arm95_leeway=1 cancel=1 refuse=1 green=1' in out
        m=re.search(r'leeway-cancel nonce='+re.escape(nonce)+
            r' arm_kr=0 cancel_kr=0 requested=(\d+) remaining=(\d+) leeway=(\d+) slop_ticks=(\d+)'
            r' remaining_covers_leeway=1 no_delivery=1 checked_past_deadline=1 observation_clock=(\d+) bounded_observation=1',out)
        assert m is not None
        requested,remaining,leeway,slop,observed=map(int,m.groups())
        assert requested>0 and leeway>0 and remaining>=requested+leeway
        assert slop==remaining-requested and observed>=remaining
    return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':
    raise SystemExit(r.main(here=HERE,sources=('timer_leeway.c',),entrypoint='timer_leeway.py',
                           private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
