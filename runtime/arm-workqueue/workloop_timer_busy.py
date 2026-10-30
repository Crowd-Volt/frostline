#!/usr/bin/env python3
"""Genuine busy-callback workloop timer capture ordering: hold a real callback via a native thread request while the pump captures a fired one-shot, then rearm or delete the live note before release."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def fields(line,skip):return dict(part.split('=',1) for part in line.split()[skip:] if '=' in part)
def one(out,prefix):
 found=[l for l in out.splitlines() if l.startswith(prefix)]
 assert len(found)==1,prefix
 return fields(found[0],3 if 'timer-busy-change' in prefix else 2)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout'];token=int(nonce,16)
  u1=token^0x5a5a1001;u2=token^0x5a5a1002;u3=token^0x5a5a1003;u4=token^0x5a5a1004;u5=token^0x5a5a1005;u6=token^0x5a5a1006
  assert f'timer-busy-complete nonce={nonce} holds=4 stale-capture=0 pending-cancel=1 same-udata-early-fire=0 earlier-deadline-rearm=1 unrelated-delete-refused=1' in out
  deliveries=[l for l in out.splitlines() if l.startswith(f'timer-busy-delivery nonce={nonce} ')]
  assert len(deliveries)==3
  seen=set()
  for line in deliveries:
   f=fields(line,2)
   assert int(f['xflags'],16)==0 and int(f['fflags'],16)==0x198
   assert not (int(f['flags'],16)&0xc000)
   assert int(f['data'])>=1 and int(f['early'])==0
   assert int(f['now'],16)>=int(f['arm-deadline'],16)
   seen.add(int(f['udata'],16))
  assert seen=={u2,u4,u6}
  for stale in (u1,u3,u5):
   assert f'timer-busy-delivery nonce={nonce} udata={stale:x} ' not in out
  for op in ('request-a','arm-a','rearm-a','request-b','arm-b','delete-b','request-c','arm-c','rearm-c','request-d','arm-d','rearm-d'):
   f=one(out,f'timer-busy-change nonce={nonce} op={op} ')
   assert int(f['n'])==0 and int(f['event_error'])==0 and int(f['arena-ok'])==1
  f=one(out,f'timer-busy-change nonce={nonce} op=delete-missing ')
  assert int(f['n'])==1 and int(f['event_error'])==2
  entered=[l for l in out.splitlines() if l.startswith(f'timer-busy-hold-entered nonce={nonce} ')]
  exited=[l for l in out.splitlines() if l.startswith(f'timer-busy-hold-exited nonce={nonce} ')]
  assert len(entered)==4 and len(exited)==4
  assert all(' timeout=0' in l for l in exited)
  assert out.count(f'timer-busy-hold-acquired nonce={nonce} ')==4
  assert out.count(f'timer-busy-hold-released nonce={nonce} active=0 timeout=0')==4
  # The stale-capture ordering proof: every control change happened while its
  # hold was busy, and each real expiry was delivered only after that change.
  for index,op in ((0,'rearm-a'),(1,'delete-b'),(2,'rearm-c'),(3,'rearm-d')):
   assert out.index(f'timer-busy-change nonce={nonce} op={op} ')>out.index(f'timer-busy-hold-entered nonce={nonce} index={index} ')
  for udata,op in ((u2,'rearm-a'),(u4,'rearm-c'),(u6,'rearm-d')):
   assert out.index(f'timer-busy-delivery nonce={nonce} udata={udata:x} ')>out.index(f'timer-busy-change nonce={nonce} op={op} ')
  for phase in 'abcd':
   assert f'timer-busy-phase-{phase} nonce={nonce} verdict=ok ' in out
  for absent in ('timer-busy-stale-capture','timer-busy-queued-fire','timer-busy-early-fire','timer-busy-old-udata','timer-busy-anomaly','timer-busy-capture-race','timer-busy-fail','timer-busy-hold-refused','timer-busy-hold-timeout'):
   assert absent not in out
 return {'real_expiries':3,'stale_capture':0,'captured_pending_cancel':1,'same_udata_no_early_fire':1,'earlier_deadline_rearm':1,'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_timer_busy.c',),entrypoint='workloop_timer_busy.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
