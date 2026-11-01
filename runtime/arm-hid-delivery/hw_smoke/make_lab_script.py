#!/usr/bin/env python3
"""Emit one self-contained lab script for the hardware-breakpoint smoke calibration.

The emitted script embeds smoke.c and smoke_gdb.py (SHA-asserted), builds the owned ELF with
the lab's gcc under the standard CPU 4-5 / AS 12 GiB limits, resolves hw_smoke_marker from the
actual ELF (nm symbol value, .text section address/offset -> file bytes), writes the same GDB
settings exit_origin_gdb.py runs under, and runs GDB once for at most 20 s in a fresh owned
directory. Output stays well under 2 MiB. Usage: make_lab_script.py OUT.py
"""
import base64
import hashlib
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
TEMPLATE = r'''
import base64,hashlib,json,os,secrets,signal,subprocess,time
from pathlib import Path
SOURCES=__SOURCES__
ROOT=Path('/run/ios-linux-lab-1000');LIMITS=['taskset','-c','4,5','prlimit','--as=12884901888','--','nice','-n','10']
GDB=Path('/usr/bin/gdb');GDB_SHA='0a7a6c0c020f1bb52054f89444aba5f2ba813b0ef4a1ff01f72ef97f7185d93c'
busy=subprocess.run(['bash','-c',"ps -eo args | grep -E 'mldr|darlingserver|DisplayHost|hw-smoke' | grep -v grep | wc -l"],capture_output=True,text=True).stdout.strip()
assert busy=='0',busy
assert hashlib.sha256(GDB.read_bytes()).hexdigest()==GDB_SHA,'gdb differs'
run=ROOT/'hw-smoke'/('hw-smoke-'+time.strftime('%Y%m%dT%H%M%SZ',time.gmtime())+'-'+secrets.token_hex(3));run.mkdir(parents=True,mode=0o700)
os.chdir(run);R={'run':str(run),'steps':{}}
for name,(digest,data) in SOURCES.items():
    raw=base64.b64decode(data);assert hashlib.sha256(raw).hexdigest()==digest,name;(run/name).write_bytes(raw)
def step(name,argv,seconds):
    with open(name+'.out','wb') as out:
        p=subprocess.Popen(LIMITS+argv,stdout=out,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,start_new_session=True)
        try:code=p.wait(timeout=seconds);timed=False
        except subprocess.TimeoutExpired:
            os.killpg(p.pid,signal.SIGKILL);code=p.wait(timeout=5);timed=True
    R['steps'][name]={'argv':argv,'exit':code,'timed_out':timed,'output_tail':Path(name+'.out').read_text(errors='replace')[-1500:]}
    return code==0 and not timed
assert step('compile',['gcc','-O1','-g0','-fno-inline','-pthread','-Wall','-Wextra','-Werror','-o','smoke','smoke.c'],60)
exe=run/'smoke';data=exe.read_bytes()
nm=subprocess.check_output(['nm','smoke'],text=True,cwd=run)
value=[int(l.split()[0],16) for l in nm.splitlines() if l.split()[-1]=='hw_smoke_marker']
assert len(value)==1,'marker symbol'
sections=subprocess.check_output(['readelf','-SW','smoke'],text=True,cwd=run)
text=[l for l in sections.splitlines() if ' .text ' in l][0].split(']',1)[1].split()
addr,off,size=int(text[2],16),int(text[3],16),int(text[4],16)
assert addr<=value[0]<addr+size-32,'marker outside .text'
fileoff=value[0]-addr+off;code32=data[fileoff:fileoff+32].hex()
config={'executable':str(exe),'sha256':hashlib.sha256(data).hexdigest(),'marker_vaddr':value[0],'marker_file_offset':fileoff,'code32':code32,'run_bound_seconds':20}
Path('gdb-config.json').write_text(json.dumps(config,indent=2)+'\n');R['config']=config
commands=['set pagination off','set confirm off','set startup-with-shell off','set disable-randomization off',
 'set follow-fork-mode child','set detach-on-fork on','set follow-exec-mode same','set non-stop off','maint set target-non-stop off',
 'set auto-load off','set auto-load safe-path /nonexistent','set debuginfod enabled off','set auto-solib-add off',
 'set may-call-functions off','set may-write-memory off','set may-write-registers off','set displaced-stepping off',
 'handle all nostop noprint pass','source '+str(run/'smoke_gdb.py'),'quit']
Path('commands.gdb').write_text('\n'.join(commands)+'\n')
started=time.monotonic()
step('gdb',[str(GDB),'--nx','--nh','--batch','-iex','set auto-load off','-iex','set auto-load safe-path /nonexistent',
    '-iex','set debuginfod enabled off','-iex','set auto-solib-add off','-iex','set may-call-functions off',
    '-x',str(run/'commands.gdb'),'--args',str(exe),'stage1'],20)
R['gdb_seconds']=time.monotonic()-started
R['gdb_result']=json.loads(Path('gdb-result.json').read_text()) if Path('gdb-result.json').exists() else None
R['leftover']=subprocess.run(['bash','-c',"ps -eo pid,args | grep -F "+str(exe)+" | grep -v grep || true"],capture_output=True,text=True).stdout
R['bytes']=sum(p.stat().st_size for p in run.iterdir())
Path('result.json').write_text(json.dumps(R,indent=2)+'\n')
g=R['gdb_result'] or {}
print(json.dumps({'run':str(run),'result_sha256':hashlib.sha256(Path('result.json').read_bytes()).hexdigest(),'passed':g.get('passed'),
 'status':g.get('status'),'exit_code':g.get('exit_code'),'exec_stops':g.get('exec_stops'),'armed':g.get('armed'),'hits':g.get('hits'),
 'other_stops':g.get('other_stops'),'error':g.get('error'),'gdb_exit':R['steps']['gdb']['exit'],'gdb_timed_out':R['steps']['gdb']['timed_out'],
 'gdb_seconds':R['gdb_seconds'],'bytes':R['bytes'],'leftover':R['leftover']}))
'''


def main():
    sources = {}
    for name in ('smoke.c', 'smoke_gdb.py'):
        raw = (HERE / name).read_bytes()
        sources[name] = (hashlib.sha256(raw).hexdigest(), base64.b64encode(raw).decode())
    Path(sys.argv[1]).write_text(TEMPLATE.replace('__SOURCES__', repr(sources)))


if __name__ == '__main__':
    main()
