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


def source_snapshot(root):
    """Bind source bytes/modes/links without following shared Git metadata."""
    rows=[]
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:]=sorted(d for d in dirs if d!='.git')
        for name in sorted(names+list(dirs)):
            if name=='.git':continue
            path=Path(directory)/name;st=path.lstat()
            row={'path':str(path.relative_to(root)),'mode':st.st_mode&0o7777}
            if path.is_symlink():row.update(type='symlink',target=os.readlink(path))
            elif path.is_file():row.update(type='file',bytes=st.st_size,sha256=sha(path))
            else:continue
            rows.append(row)
    return sorted(rows,key=lambda row:row['path'])


def prepared_source(private, path, expected, patches):
    path=Path(path).resolve();assert path.is_relative_to(private/'runs') and path.name=='core.json'
    assert sha(path)==expected, 'prepared source producer receipt hash'
    prior=json.loads(path.read_text());label=path.parent.name
    assert re.fullmatch(r'[A-Za-z0-9_-]+',label)
    src=private/'src'/('darling-'+label)
    receipt=Path(prior['patch_receipt']);assert receipt==path.parent/'hello-patches.json'
    r=json.loads(receipt.read_text());assert r['source_tree']==str(src)
    identity=lambda rows:[(p['repo'],p['sha256']) for p in rows]
    assert identity(prior['effective_patches'])==identity(patches)==identity(r['applied_after_core_build_source'])
    for rel, binding in r['repos'].items():
        diff=subprocess.check_output(['git','diff'],cwd=src/rel)
        assert hashlib.sha256(diff).hexdigest()==binding['worktree_diff_sha256'], 'prepared source diff changed: '+rel
    for item in r['applied_after_core_build_source']:
        assert subprocess.check_output(['git','rev-parse','HEAD'],cwd=src/item['repo']).decode().strip()==item['repo_head']
    return src, {'producer':str(path),'producer_sha256':expected,'patch_receipt':str(receipt),
                 'patch_receipt_sha256':sha(receipt),'source_label':label,
                 'credit':'Authenticated prepared source only; fresh configure and all six target builds; no compiler objects reused.'}


def main(*, here=HERE, private=PRIVATE, kind='arm-cpu-query-core-build'):
    here=Path(here).resolve();private=workspace.redirect_private(private)
    assert private.is_relative_to(workspace.output_root())
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--label',required=True)
    ap.add_argument('--prepared-source-record',type=Path);ap.add_argument('--prepared-source-sha256');args=ap.parse_args()
    if (args.prepared_source_record is None)!=(args.prepared_source_sha256 is None):ap.error('prepared source record and hash are required together')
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
        if args.prepared_source_record is None:
            assert hb.core_build('source','--label',args.label,'--patched')==0
            record['patch_receipt']=hb.apply_patches(args.label,links)
            src=private/'src'/('darling-'+args.label)
        else:
            src,prepared=prepared_source(private,args.prepared_source_record,args.prepared_source_sha256,hb.LOCK['patches'])
            record['prepared_source']=prepared
            before=source_snapshot(src)
            source_proof=run/'prepared-source-files.json';source_proof.write_text(json.dumps(before,indent=2)+'\n')
            prepared['files_proof']={'path':str(source_proof),'sha256':sha(source_proof),'entries':len(before)}
        for item in inputs['source_headers']:
            p=src/item.get('repo','src/external/xnu')/item['path'];assert sha(p)==item['after_sha256'], 'patched source pin mismatch: '+str(p)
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
        def build_step(*argv):
            if not args.prepared_source_record:return hb.core_build(*argv)
            guard=Path(__file__).parent/'source_guard.py'
            allowed=[private/'build',private/'runs',Path(os.environ['TMPDIR'])]
            for root in allowed:root.mkdir(exist_ok=True)
            record['prepared_source']['write_guard']={'source':str(guard),'sha256':sha(guard),'allowed_outputs':list(map(str,allowed))}
            command=[sys.executable,'-B','-I',str(guard)]
            for root in allowed:command+=['--allow-output',str(root)]
            command+=['--',sys.executable,'-I',str(Path(hb.BOOTSTRAP)/'core_build.py'),*argv]
            return subprocess.run(command,env=dict(os.environ,ARM_BOOTSTRAP_PRIVATE=str(private))).returncode
        assert build_step('configure','--label',args.label,*(['--source-label',record['prepared_source']['source_label']] if args.prepared_source_record else []))==0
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
        assert build_step('build','--label',args.label)==0
        for consumer in record['source_consumers']:
            item=consumer['binding']
            assert sha(src/item['canonical'])==item['canonical_sha256']
            assert sha(src/item['compiled'])==item['compiled_sha256']
            assert sha(build_dir/'build.ninja')==consumer['ninja_sha256']
            consumer['object_sha256']=sha(consumer['object'])
        assert build_step('inspect','--label',args.label)==0
        inspection=sorted(run.glob('inspect-*.json'));assert len(inspection)==1
        data=json.loads(inspection[0].read_text());assert not data['missing']
        build_dir=private/'build'/args.label
        artifacts={str(Path(a['path']).relative_to(build_dir)):a for a in data['artifacts']}
        assert set(artifacts)==set(prior)
        for a in artifacts.values():assert sha(a['path'])==a['sha256']
        for a in prior.values():assert sha(a['path'])==a['sha256']
        if args.prepared_source_record:
            assert source_snapshot(src)==before, 'prepared source changed during fresh build'
            assert sha(args.prepared_source_record)==args.prepared_source_sha256
            record['prepared_source']['unchanged_after_build']=True
        record.update(status='built_not_executed',passed=True,build={'label':args.label,'source_tree':str(src),'build_tree':str(build_dir),'artifacts':artifacts},inspection={'path':str(inspection[0]),'sha256':sha(inspection[0])},old_core_unchanged=True)
    except BaseException as exc:
        record.update(status='failed',passed=False,error=repr(exc));raise
    finally:
        (run/'core.json').write_text(json.dumps(record,indent=2)+'\n')
        print(json.dumps({'record':str(run/'core.json'),'sha256':sha(run/'core.json'),'passed':record['passed']}),flush=True)
    return 0

if __name__=='__main__':raise SystemExit(main())
