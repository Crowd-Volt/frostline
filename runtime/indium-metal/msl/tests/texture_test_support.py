"""Own numeric AIR forwarding probes, not texture execution on a GPU."""
import importlib.util,os,re,shutil,struct,subprocess,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]

def mock(symbol,ret,args,checks,value):
 lines=[];conditions=[]
 for n,(name,ty,lane,expected) in enumerate(checks):
  if lane is not None:
   v=f'%lane{n}';vt=next(t for t,k in args if k==name);lines.append(f'{v} = extractelement {vt} %{name}, i32 {lane}')
  else:v='%'+name
  c=f'%check{n}';lines.append(f'{c} = {"fcmp oeq" if ty=="float" else "icmp eq"} {ty} {v}, {expected}');conditions.append(c)
 cond=conditions[0]
 for n,c in enumerate(conditions[1:]):
  lines.append(f'%and{n} = and i1 {cond}, {c}');cond=f'%and{n}'
 element='float' if 'float' in ret else 'i32'
 literal=lambda v: str(float(v)) if element=='float' else str(int(v))
 constant=(literal(value) if ret in ('float','i32') else '<'+','.join(element+' '+literal(value+i) for i in range(4))+'>')
 bad=(literal(-1) if ret in ('float','i32') else '<'+','.join(element+' '+literal(-1) for _ in range(4))+'>')
 lines+= [f'%v = select i1 {cond}, {ret} {constant}, {ret} {bad}',f'ret {ret} %v']
 return 'define '+ret+' @'+symbol+'('+','.join(t+' %'+n for t,n in args)+') {\n'+'\n'.join(lines)+'\n}'
