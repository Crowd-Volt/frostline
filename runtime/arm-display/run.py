#!/usr/bin/env python3
"""Measure the process-local software-display endpoint through genuine BKS/XPC."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import resource
import secrets
import signal
import subprocess
import time

HERE=Path(__file__).resolve().parent
LAB=Path('/home/user/work/ios-linux-lab')
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def load(name,path):
 s=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
# Explicit admission for the distinct, default-OFF incremental record kind.
_incremental=load('incremental_admission',HERE.parent/'arm-workqueue/incremental_admission.py')

def main():
 a=argparse.ArgumentParser();a.add_argument('--core',type=Path,required=True);a.add_argument('--core-sha256',required=True);a.add_argument('--client-case',choices=['display','ca-enumeration','ca-mode','preferences','xpc-sync','xpc-async','xpc-async-lifecycle','xpc-sync-mutant','workloop-sync','workloop-cross'],default='display');a.add_argument('--trace-machports',action='store_true');_incremental.cli_opt_in(a);args=a.parse_args()
 resource.setrlimit(resource.RLIMIT_CORE,(0,0));os.umask(0o077)
 w=Path('/run/user/1000/ios-linux-lab-1000');workspace=load('display_workspace',HERE.parent/'arm-cpu-query/workspace.py');output=workspace.output_root() if os.environ.get('ARM_RUNTIME_OUTPUT_ROOT') else workspace._checked_private_root(w);r=output/'arm-display/r'/(time.strftime('%Y%m%dT%H%M%SZ',time.gmtime())+'-'+secrets.token_hex(2));r.mkdir(parents=True);print(r,flush=True)
 rec={'kind':'experimental-process-local-software-display-probe','passed':False,'ui_passed':False,'steps':[], 'source_files':{p.name:sha(p) for p in [HERE/'display.c',HERE/'bootstrap_wire.h',HERE/'ca_display_wire.h',HERE/'ca_display_info.h',HERE/'linux_child.c',HERE/'xpc_sync.c',HERE/'workloop_sync.c',HERE/'probe.m',HERE/'run.py']}}
 rec['client_case']=args.client_case
 rec['claim']={'ca-mode':'Actual CADisplay mode and UIKit screen geometry from the real framebuffer; no rendered frame, input, animation or frame-clock credit','ca-enumeration':'Actual OOL receive and CoreFoundation parse twice, genuine QuartzCore CADisplay enumeration, and three real refusal replies; no mode or UI credit','display':'Actual BKS startup completion','preferences':'Actual read-only CFPreferences call completion; no value, persistence, UI or parity qualification','xpc-sync':'Actual anonymous XPC synchronous nonce request/reply on a dispatch workloop','xpc-async':'Actual anonymous XPC asynchronous nonce request/reply on a dispatch workloop','xpc-async-lifecycle':'Actual asynchronous XPC nonce request/reply with read-only public Mach right lifecycle queries; transport success still required','xpc-sync-mutant':'Negative actual XPC reply-nonce control; no positive synchronous IPC credit','workloop-cross':'Actual independent dispatch workloops; A must receive a nonce from B while its own callback is waiting', 'workloop-sync':'Actual contended dispatch_sync on a serial queue targeting a workloop; real blocker release and ordering required'}[args.client_case]
 def save():(r/'result.json').write_text(json.dumps(rec,indent=2)+'\n')
 limits=['taskset','-c','4,5','prlimit','--as=12884901888','--','nice','-n','10']
 def command(name,argv):
  step={'name':name,'argv':list(map(str,limits+argv))};rec['steps'].append(step);save()
  with (r/(name+'.stdout')).open('xb') as out,(r/(name+'.stderr')).open('xb') as err:p=subprocess.run(step['argv'],stdout=out,stderr=err,timeout=90)
  step['exit']=p.returncode;save();assert p.returncode==0,name
 try:
  assert sha(args.core)==args.core_sha256;core=json.loads(args.core.read_text())
  if core.get('kind')=='arm-workqueue-incremental-core-build':
   # Refuses unless the exact SHA-pinned admission names this core; never a passed flag alone.
   _incremental.admit({'path':str(args.core),'sha256':args.core_sha256},_incremental.from_cli(args))
   rec['incremental_admission']={'path':str(args.incremental_admission),'sha256':args.incremental_admission_sha256}
  else:
   assert core.get('kind')=='arm-workqueue-core-build','unknown core record kind refused'
   assert args.incremental_admission is None and args.incremental_admission_sha256 is None,'admission is only for the incremental kind'
  assert core['passed']
  assert core['inputs']==json.loads((HERE.parent/'arm-workqueue/inputs.json').read_text());build=core['build']
  for entry in build['artifacts'].values():assert sha(entry['path'])==entry['sha256']
  rec['core']={'path':str(args.core),'sha256':args.core_sha256};h=load('hello',LAB/'arm-hello/tool/015d75f57f53/runtime/arm-hello/hello.py');h.limits=lambda:limits.copy()
  u=load('ui',HERE.parent/'ui-frame-probe/run.py');formal=json.loads(u.FORMAL.read_text())
  rtargs=argparse.Namespace(runtime_composition=LAB/'ui-runtime-inputs/ios-26.5-23F77-ui-20261029T210209Z-cc71e0-expanded',runtime_receipt='da9b13f677ec962ffa89955b64bccab8309265545ab3e7f78eb938bc4cd8685a')
  runtime=u.selected_runtime(rtargs,h,formal,r,command);rec['runtime']={k:v for k,v in runtime.items() if k!='manifest'}
  lane=h.LOCK['compiler'];root=Path(lane['root']);sdk=root/lane['sdk'];clang=root/lane['clang'];ld=root/lane['ld'];rec['compiler']={'clang':str(clang),'clang_sha256':sha(clang),'ld':str(ld),'ld_sha256':sha(ld),'sdk_settings_sha256':sha(sdk/'SDKSettings.json')}
  for source in ['display.c','linux_child.c','xpc_sync.c','workloop_sync.c','probe.m']:command('compile-'+source,[clang,'-target','arm64-apple-ios15.1-simulator','-isysroot',sdk,'-fblocks','-Wall','-Wextra','-O0','-g','-c',HERE/source,'-o',r/(source+'.o')])
  command('link',[ld,'-arch','arm64','-platform_version','ios-simulator','15.1','26.5','-syslibroot',sdk,'-undefined','error','-twolevel_namespace',r/'display.c.o',r/'linux_child.c.o',r/'xpc_sync.c.o',r/'workloop_sync.c.o',r/'probe.m.o','-o',r/'probe','-lSystem','-lobjc','-framework','Foundation','-framework','UIKit','-framework','CoreGraphics'])
  rec['native']=h.describe_fixture(str(r/'probe'));h.require_runnable(rec['native'])
  prefix,files=h.make_prefix(str(r),build,str(r/'probe'));(Path(prefix)/'frames').mkdir();(Path(prefix)/'shared-resources').mkdir();(Path(prefix)/'Users/runner').mkdir(parents=True)
  add=load('addition',HERE.parent/'ui-runtime-inputs/additions.py');rec['addition']=add.install(w/'ui-runtime-additions/trampolines-input-20261030T132804Z-a908ca','094d473b5ea86c1632212de71462b20641146bfda403582afbc3e17eccaeab8b',prefix,files)
  env=h.base_env(prefix,runtime,{h.PROFILE_VARIABLE:'experimental-darwin23',h.EMULATION_VARIABLE:h.EMULATION});env.update(SIMULATOR_ROOT=env['DYLD_ROOT_PATH'],SIMULATOR_SHARED_RESOURCES_DIRECTORY='/shared-resources',XPC_SIMULATOR_LAUNCHD_NAME='com.rowan.ios-linux.display.bootstrap',XPC_SERVICE_NAME='com.rowan.ios-linux.display.probe',TMPDIR=str(w/'tmp'),HOME='/Users/runner')
  if args.trace_machports:env['DARLING_TRACE_MACHPORT']='1'
  argv=limits+[build['artifacts'][h.MLDR]['path'],prefix+'/bin/hello',build['artifacts'][h.MLDR]['path'],prefix+'/bin/hello',env['__mldr_sockpath'],prefix]
  if args.client_case!='display':argv.append('--'+args.client_case+'-client')
  rec['launch']={'argv':argv,'env':env};save()
  with h.Server(str(r),build,prefix) as server:
   with (r/'stdout.log').open('xb') as out,(r/'stderr.log').open('xb') as err:
    p=subprocess.Popen(argv,stdout=out,stderr=err,env=env,start_new_session=True)
    try:rec['launch']['exit']=p.wait(timeout=30)
    except subprocess.TimeoutExpired:os.killpg(p.pid,signal.SIGKILL);rec['launch'].update(exit=p.wait(),timed_out=True)
    finally:h.kill_session(p.pid)
  rec['server']=server.record;rec['addition']=add.after(rec['addition'])
  for entry in build['artifacts'].values():assert sha(entry['path'])==entry['sha256']
  command('runtime-after',[os.sys.executable,'-B','-I',HERE.parent/'ui-runtime-inputs/inputs.py','verify','--directory',rtargs.runtime_composition,'--receipt',rtargs.runtime_receipt,'--out',r/'runtime-after.json'])
  marker='display-ca-mode-complete genuine=1 uikit-geometry=1 rendered-frame=0 input=0 frame-clock=0' if args.client_case=='ca-mode' else 'display-ca-enum-complete replies=2 genuine=1 refusals=3 ui-credit=0' if args.client_case=='ca-enumeration' else 'display-actual-BKS-start rc=1' if args.client_case=='display' else 'display-preferences-return' if args.client_case=='preferences' else 'display-workloop-cross-complete' if args.client_case=='workloop-cross' else 'display-workloop-complete' if args.client_case=='workloop-sync' else 'display-xpc-complete'
  expected=31 if args.client_case=='xpc-sync-mutant' else 0
  output=(r/'stdout.log').read_text()
  rec['passed']=rec['launch']['exit']==expected and marker in output and (not args.client_case.startswith('xpc-') or ('echo_ok=0' if expected else 'echo_ok=1') in output);rec['status']='measured'
  if args.client_case=='workloop-sync':rec['passed']=rec['passed'] and 'order_ok=1' in output
 except Exception as e:rec.update(status='blocked',error=repr(e))
 rec['finished_utc']=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime());save();print(json.dumps({k:rec.get(k) for k in ['status','error','passed','launch']}),flush=True);return 0 if rec['passed'] else 1
if __name__=='__main__':raise SystemExit(main())
