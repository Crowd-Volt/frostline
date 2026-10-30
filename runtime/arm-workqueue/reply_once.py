#!/usr/bin/env python3
"""Genuine modern send-once reply delivery and exact ordinary-destination classification; no UI/parity credit."""
import importlib.util,re
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 expected={'request-receive','request-send','reply-receive','genuine-request-sent',
  'request-value-and-send-once','actual-send-once-type','ordinary-send-once-class',
  'classification-kept-right','modern-send-once-reply','caller-bytes-unchanged',
  'send-once-consumed','actual-reply-not-notification','kernel-object-still-classified',
  'modern-kernel-destination-refused','consumed-right-refused'}
 for row in executions:
  checks=re.findall(r'^reply-once-check nonce=\S+ name=(\S+) passed=([01])$',row['stdout'],re.M)
  assert len(checks)==len(expected) and {name for name,_ in checks}==expected and all(ok=='1'for _,ok in checks),checks
 return {'checks_per_execution':15,'claim':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('reply_once.c',),entrypoint='reply_once.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
