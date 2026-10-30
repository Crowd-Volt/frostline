#!/usr/bin/env python3
"""Fresh six-target host core using the frozen recipe plus the CPU-query ABI declaration repair."""
import argparse
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
_workspace_spec = importlib.util.spec_from_file_location('runtime_workspace', HERE / 'workspace.py')
workspace = importlib.util.module_from_spec(_workspace_spec)
_workspace_spec.loader.exec_module(workspace)
PRIVATE = Path('/home/user/work/ios-linux-lab/arm-cpu-query')
FORMAL = Path('/home/user/work/ios-linux-lab/arm-hello/exec/20261029T183832Z-07be2e/result.json')
FORMAL_SHA = '62fb1d7e7670832104b3ca937bcfd2e7be5797fc61096b45f474313f43139ab7'


def sha(p):
    h = hashlib.sha256()
    with open(p,'rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()


def main(*, here=HERE, private=PRIVATE, kind='arm-cpu-query-core-build'):
    here=Path(here).resolve();private=workspace.redirect_private(private)
    assert private.is_relative_to(workspace.output_root())
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--label',required=True);args=ap.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]+',args.label):ap.error('invalid label')
    inputs=json.loads((here/'inputs.json').read_text());old=here.parent/'arm-hello'
    assert sha(old/'hello.lock.json')==inputs['baseline_hello_lock_sha256']
    assert sha(old/'hello_build.py')==inputs['baseline_hello_build_sha256']
    patches=inputs.get('patches',[inputs.get('patch')])
    assert patches and all(patches)
    for item in patches:assert sha(here/item['file'])==item['sha256']
    assert sha(FORMAL)==FORMAL_SHA
    prior=json.loads(FORMAL.read_text())['build']['artifacts']
    for data in prior.values():assert sha(data['path'])==data['sha256']
    for p in (private/'src'/('darling-'+args.label),private/'build'/args.label,private/'runs'/args.label):
        if p.exists():raise SystemExit('existing label output refused: '+str(p))
    run=private/'runs'/args.label;run.mkdir(parents=True)
    spec=importlib.util.spec_from_file_location('frozen_hello_build',old/'hello_build.py')
    hb=importlib.util.module_from_spec(spec);spec.loader.exec_module(hb)
    hb.PRIVATE=str(private);hb.LOCK=copy.deepcopy(hb.LOCK)
    for item in patches:
        hb.LOCK['patches'].append({'file':str((here/item['file']).resolve()),'repo':item['repo'],'sha256':item['sha256'],'reason':item.get('reason','Match the existing fixed-argument definition; prevent getcpu from using unrelated live caller registers as output pointers.')})
    record={'kind':kind,'inputs':inputs,'source_commit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=here).decode().strip(),'effective_patches':hb.LOCK['patches'],'status':'building','passed':False}
    (run/'effective-inputs.json').write_text(json.dumps(record,indent=2)+'\n')
    try:
        hb.check_bootstrap();links=hb.link_shared()
        assert hb.core_build('source','--label',args.label,'--patched')==0
        record['patch_receipt']=hb.apply_patches(args.label,links)
        src=private/'src'/('darling-'+args.label)
        for item in inputs['source_headers']:
            p=src/item.get('repo','src/external/xnu')/item['path'];assert sha(p)==item['after_sha256']
        record['source_repositories']={}
        for relative, expected in inputs.get('source_repositories',{}).items():
            repo=src/relative;assert repo.resolve().is_relative_to(src.resolve())
            actual=subprocess.check_output(['git','rev-parse','HEAD'],cwd=repo).decode().strip()
            assert actual==expected
            bound_changes={item['path'] for item in inputs['source_headers']
                           if item.get('repo','src/external/xnu')==relative
                           and item['before_sha256']!=item['after_sha256']}
            actual_changes=set(subprocess.check_output(['git','diff','--name-only','HEAD','--'],cwd=repo).decode().splitlines())
            assert actual_changes==bound_changes, 'repository changes differ from individually hash-bound patched files'
            assert not subprocess.check_output(['git','ls-files','--others','--exclude-standard'],cwd=repo).strip()
            record['source_repositories'][relative]=actual
        assert hb.core_build('configure','--label',args.label)==0
        build_dir=private/'build'/args.label
        record['source_consumers']=[]
        for item in inputs.get('source_consumers',[]):
            canonical=src/item['canonical'];compiled=src/item['compiled'];resolved=src/item['resolved']
            assert compiled.resolve()==resolved.resolve() and resolved.resolve().is_relative_to(src.resolve())
            assert sha(canonical)==item['canonical_sha256'] and sha(compiled)==item['compiled_sha256']
            body=canonical.read_bytes();actual=compiled.read_bytes();assert actual.startswith(body)
            assert hashlib.sha256(actual[len(body):]).hexdigest()==item['suffix_sha256']
            ninja=build_dir/'build.ninja'
            lines=[line for line in ninja.read_text().splitlines() if line.startswith('build ') and '.S.o: ' in line and ' '+str(compiled)+' ' in line]
            assert len(lines)==1
            obj=build_dir/lines[0][6:].split(': ',1)[0]
            record['source_consumers'].append({'binding':item,'ninja_sha256':sha(ninja),'producer_line':lines[0],'object':str(obj)})
        assert hb.core_build('build','--label',args.label,'--keep-going')==0
        for consumer in record['source_consumers']:
            item=consumer['binding']
            assert sha(src/item['canonical'])==item['canonical_sha256']
            assert sha(src/item['compiled'])==item['compiled_sha256']
            assert sha(build_dir/'build.ninja')==consumer['ninja_sha256']
            consumer['object_sha256']=sha(consumer['object'])
        assert hb.core_build('inspect','--label',args.label)==0
        inspection=sorted(run.glob('inspect-*.json'));assert len(inspection)==1
        data=json.loads(inspection[0].read_text());assert not data['missing']
        build_dir=private/'build'/args.label
        artifacts={str(Path(a['path']).relative_to(build_dir)):a for a in data['artifacts']}
        assert set(artifacts)==set(prior)
        for a in artifacts.values():assert sha(a['path'])==a['sha256']
        for a in prior.values():assert sha(a['path'])==a['sha256']
        record.update(status='built_not_executed',passed=True,build={'label':args.label,'source_tree':str(src),'build_tree':str(build_dir),'artifacts':artifacts},inspection={'path':str(inspection[0]),'sha256':sha(inspection[0])},old_core_unchanged=True)
    except BaseException as exc:
        record.update(status='failed',passed=False,error=repr(exc));raise
    finally:
        (run/'core.json').write_text(json.dumps(record,indent=2)+'\n')
        print(json.dumps({'record':str(run/'core.json'),'sha256':sha(run/'core.json'),'passed':record['passed']}),flush=True)
    return 0

if __name__=='__main__':raise SystemExit(main())
