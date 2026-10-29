#!/usr/bin/env python3
"""One bounded SSH attempt per pinned input file, into a fresh private directory.

No retries, agent forwarding, proxies, deletion or reuse of staging. Failed
incoming files are retained with their observed byte count and hash in the log.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import time

SSH = ['ssh', '-o', 'BatchMode=yes', '-o', 'ForwardAgent=no', '-o', 'ClearAllForwardings=yes',
       '-o', 'ConnectTimeout=12', '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=2',
       '-o', 'Compression=no']
REMOTE = r'''
import hashlib,json,os,sys
root,rel,want,expected,token=sys.argv[1:]
dest=os.path.join(root,rel)
tmp=dest+'.incoming-'+token
h=hashlib.sha256();n=0
with open(tmp,'xb') as f:
 while True:
  b=sys.stdin.buffer.read(1<<20)
  if not b:break
  f.write(b);h.update(b);n+=len(b)
 f.flush();os.fsync(f.fileno())
ok=n==int(expected) and h.hexdigest()==want and not os.path.lexists(dest)
if ok:os.rename(tmp,dest)
print(json.dumps({'pass':ok,'bytes':n,'sha256':h.hexdigest(),'path':dest if ok else tmp}),flush=True)
sys.exit(0 if ok else 2)
'''


def sha(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for b in iter(lambda:f.read(1<<20),b''):h.update(b)
    return h.hexdigest()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--inventory',required=True,help='JSON array: path, source, bytes, sha256')
    p.add_argument('--remote',required=True)
    p.add_argument('--dest',required=True)
    p.add_argument('--log',required=True)
    p.add_argument('--file-timeout',type=int,default=180)
    args=p.parse_args()
    entries=json.loads(Path(args.inventory).read_text())
    dirs=set()
    seen=set()
    for e in entries:
        parts=e['path'].split('/')
        if not parts or any(x in ('','.','..') for x in parts) or '\0' in e['path']:
            raise SystemExit('unsafe inventory path')
        if e['path'] in seen:raise SystemExit('duplicate inventory path')
        seen.add(e['path'])
        dirs.update('/'.join(parts[:i]) for i in range(1,len(parts)))
        if Path(e['source']).stat().st_size!=e['bytes'] or sha(e['source'])!=e['sha256']:
            raise SystemExit('source inventory hash mismatch: '+e['path'])
    with open(args.log,'x',buffering=1) as log:
        def record(value):
            value['utc']=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())
            log.write(json.dumps(value,sort_keys=True)+'\n')
        def call(script,stdin=None,timeout=40):
            cmd=SSH+[args.remote,script]
            t=time.monotonic()
            try:
                r=subprocess.run(cmd,stdin=stdin,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
                value={'argv':cmd,'exit':r.returncode,'stdout':r.stdout.decode(errors='replace'),
                       'stderr':r.stderr.decode(errors='replace'),'seconds':round(time.monotonic()-t,3)}
            except subprocess.TimeoutExpired as exc:
                value={'argv':cmd,'exit':'timeout','stdout':(exc.stdout or b'').decode(errors='replace'),
                       'stderr':(exc.stderr or b'').decode(errors='replace'),'seconds':round(time.monotonic()-t,3)}
            record(value)
            return value
        record({'kind':'ui-runtime-input-transfer','inventory_sha256':sha(args.inventory),
                'remote':args.remote,'destination':args.dest,'total_bytes':sum(e['bytes'] for e in entries),
                'file_timeout':args.file_timeout,'retries':0})
        init='import os,sys; root=sys.argv[1]; os.makedirs(os.path.dirname(root),exist_ok=True); os.mkdir(root,0o700); '+\
             '[os.mkdir(os.path.join(root,p),0o700) for p in '+repr(sorted(dirs,key=lambda x:(x.count('/'),x)))+']'
        r=call(shlex.join(['python3','-c',init,args.dest]))
        if r['exit']!=0:return 2
        for e in entries:
            token=secrets.token_hex(4)
            script=shlex.join(['python3','-c',REMOTE,args.dest,e['path'],e['sha256'],str(e['bytes']),token])
            with open(e['source'],'rb') as f:r=call(script,stdin=f,timeout=args.file_timeout)
            if r['exit']!=0:
                partial=os.path.join(args.dest,e['path'])+'.incoming-'+token
                probe="""import hashlib,json,sys
p=sys.argv[1]; h=hashlib.sha256(); n=0
with open(p,'rb') as f:
 for b in iter(lambda:f.read(1<<20),b''):
  h.update(b); n+=len(b)
print(json.dumps({'path':p,'bytes':n,'sha256':h.hexdigest()}))
"""
                call(shlex.join(['python3','-c',probe,partial]))
                record({'complete':False,'stopped_at':e['path'],'expected_bytes':e['bytes'],
                        'expected_sha256':e['sha256'],'partial_path':partial})
                return 2
            actual=json.loads(r['stdout'])
            if not actual['pass'] or actual['sha256']!=e['sha256'] or actual['bytes']!=e['bytes']:
                raise SystemExit('remote response mismatch')
            print(json.dumps({'remote':args.remote,'path':e['path'],'bytes':e['bytes'],'sha256':e['sha256']}),flush=True)
        record({'complete':True,'files':len(entries),'bytes':sum(e['bytes'] for e in entries)})
    return 0


if __name__=='__main__':
    raise SystemExit(main())
