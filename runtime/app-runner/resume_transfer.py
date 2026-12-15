#!/usr/bin/env python3
"""Resume authenticated input delivery in new files, retaining all failed partials."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import threading
import time

SSH = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ForwardAgent=no', '-o', 'IdentityAgent=none',
       '-o', 'ControlMaster=no', '-o', 'ControlPath=none', '-o', 'ProxyCommand=none', '-o', 'ProxyJump=none',
       '-o', 'ConnectTimeout=20', '-o', 'ServerAliveInterval=60', '-o', 'ServerAliveCountMax=10',
       '-o', 'IPQoS=throughput']
QUERY = r'''
from pathlib import Path
import hashlib,json,sys
p=Path(sys.argv[1]);out=[]
for f in ([p] if p.exists() else [])+sorted(p.parent.glob(p.name+'.incoming-*')):
 a=f.stat();h=hashlib.sha256()
 with f.open('rb') as s:
  for b in iter(lambda:s.read(1<<20),b''):h.update(b)
 assert f.stat().st_size==a.st_size and f.stat().st_mtime_ns==a.st_mtime_ns
 out.append({'path':str(f),'bytes':a.st_size,'sha256':h.hexdigest(),'final':f==p})
print(json.dumps(out))
'''
RECEIVE = r'''
from pathlib import Path
import hashlib,json,sys,os
p=Path(sys.argv[1]);want=sys.argv[2];size=int(sys.argv[3]);n=int(sys.argv[4]);prefix=sys.argv[5];digest=sys.argv[6];token=sys.argv[7]
assert not p.exists();h=hashlib.sha256();tmp=p.with_name(p.name+'.incoming-recovery-'+token)
with tmp.open('xb') as out:
 if n:
  f=Path(prefix);before=f.stat();assert before.st_size==n
  with f.open('rb') as source:
   for b in iter(lambda:source.read(1<<20),b''):out.write(b);h.update(b)
  assert h.hexdigest()==digest and f.stat().st_mtime_ns==before.st_mtime_ns and f.stat().st_size==n
 count=n
 for b in iter(lambda:sys.stdin.buffer.read(1<<20),b''):out.write(b);h.update(b);count+=len(b)
 out.flush();os.fsync(out.fileno())
ok=count==size and h.hexdigest()==want and not p.exists()
if ok:os.rename(tmp,p)
print(json.dumps({'passed':ok,'bytes':count,'sha256':h.hexdigest(),'path':str(p if ok else tmp),'recovered_prefix_bytes':n}))
raise SystemExit(0 if ok else 2)
'''

def hash_prefix(path, size=None):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        remaining = size
        while remaining is None or remaining:
            b = f.read(1 << 20 if remaining is None else min(1 << 20, remaining))
            if not b:
                break
            h.update(b)
            if remaining is not None:
                remaining -= len(b)
        if remaining not in (None, 0):
            raise ValueError('short source')
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--inventory', required=True, help='source, remote_path, bytes, sha256')
    ap.add_argument('--remote', required=True)
    ap.add_argument('--log', required=True)
    args = ap.parse_args()
    entries = json.loads(Path(args.inventory).read_text())
    assert len({e['remote_path'] for e in entries}) == len(entries)
    for e in entries:
        assert Path(e['remote_path']).is_absolute() and '..' not in Path(e['remote_path']).parts
        assert Path(e['source']).stat().st_size == e['bytes'] and hash_prefix(e['source']) == e['sha256']
    env = {k:v for k,v in os.environ.items() if k not in ('SSH_AUTH_SOCK', 'SSH_AGENT_PID')}
    lock = threading.Lock()
    with open(args.log, 'x', buffering=1) as log:
        def record(row):
            with lock:
                row['utc'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
                log.write(json.dumps(row, sort_keys=True)+'\n')
        record({'kind':'authenticated-partial-recovery','source_sha256':hash_prefix(__file__),
                'workers':2,'source_commit':subprocess.check_output(['git','rev-parse','HEAD']).decode().strip()})
        def send(e):
            query = SSH+[args.remote,shlex.join(['python3','-B','-c',QUERY,e['remote_path']])]
            p = subprocess.run(query,capture_output=True,env=env,timeout=100)
            record({'stage':'inspect','path':e['remote_path'],'exit':p.returncode,'stdout':p.stdout.decode(errors='replace'),'stderr':p.stderr.decode(errors='replace')})
            if p.returncode:
                return False
            candidates = json.loads(p.stdout)
            for c in candidates:
                if c['final']:
                    assert c['bytes']==e['bytes'] and c['sha256']==e['sha256']
                    record({'stage':'existing-authenticated','path':e['remote_path']});return True
            usable = [c for c in candidates if c['bytes']<=e['bytes'] and hash_prefix(e['source'],c['bytes'])==c['sha256']]
            prefix = max(usable,key=lambda c:c['bytes']) if usable else {'path':'','bytes':0,'sha256':hashlib.sha256(b'').hexdigest()}
            argv=SSH+[args.remote,shlex.join(['python3','-B','-c',RECEIVE,e['remote_path'],e['sha256'],str(e['bytes']),str(prefix['bytes']),prefix['path'],prefix['sha256'],secrets.token_hex(4)])]
            record({'stage':'recover-start','path':e['remote_path'],'prefix':prefix,'remaining_bytes':e['bytes']-prefix['bytes'],'argv':argv})
            start=time.monotonic()
            try:
                with open(e['source'],'rb') as f:
                    f.seek(prefix['bytes']);p=subprocess.run(argv,stdin=f,capture_output=True,env=env,timeout=1200)
                result=json.loads(p.stdout) if p.returncode==0 else {}
                ok=p.returncode==0 and result.get('passed') is True and result.get('sha256')==e['sha256'] and result.get('bytes')==e['bytes']
                record({'stage':'recover-end','path':e['remote_path'],'exit':p.returncode,'passed':ok,'result':result,'stderr':p.stderr.decode(errors='replace'),'seconds':time.monotonic()-start})
            except Exception as exc:
                ok=False;record({'stage':'recover-end','path':e['remote_path'],'passed':False,'error':repr(exc)})
            print(json.dumps({'path':e['remote_path'],'passed':ok}),flush=True);return ok
        with ThreadPoolExecutor(max_workers=2) as pool:
            result=list(pool.map(send,entries))
        record({'complete':all(result),'files':len(entries),'authenticated':sum(result)})
    return 0 if all(result) else 2

if __name__ == '__main__':
    raise SystemExit(main())
