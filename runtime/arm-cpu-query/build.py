#!/usr/bin/env python3
"""Fresh six-target host core using the frozen recipe plus the CPU-query ABI declaration repair."""
import argparse
import copy
import errno
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
_workspace_spec = importlib.util.spec_from_file_location('runtime_workspace', HERE / 'workspace.py')
workspace = importlib.util.module_from_spec(_workspace_spec)
_workspace_spec.loader.exec_module(workspace)
PRIVATE = Path(os.path.expanduser('~/work/ios-linux-lab')) / 'arm-cpu-query'   # the running account's lab work tree (<LAB_WORK>, as hello.py resolves it)
FORMAL = PRIVATE.parent / 'arm-hello/exec/20261029T183832Z-07be2e/result.json'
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


def configure_output_storage(private, label, root):
    """Only new mutable outputs move; authenticated historical sources stay put."""
    if root not in workspace.allowed_roots() or root==workspace.LAB or root==workspace.output_root():
        raise ValueError('build output root must be another validated private memory workspace')
    relative=private.relative_to(workspace.output_root())
    physical=root/relative/'build'/label
    proofs=root/relative/'source-proofs'/label
    if physical.exists() or physical.is_symlink() or proofs.exists() or proofs.is_symlink():
        raise ValueError('existing external output label refused')
    for parent in (proofs.parent,physical.parent):
        for ancestor in (parent,*parent.parents):
            if ancestor==root:break
            if ancestor.exists() and ancestor.resolve()!=ancestor:
                raise ValueError('external output parent is a symlink')
    proofs.mkdir(parents=True,mode=0o700)
    physical.parent.mkdir(parents=True,exist_ok=True)
    assert proofs.resolve()==proofs and physical.parent.resolve()==physical.parent
    return {'root':str(root),'physical_build':str(physical),'proof_directory':str(proofs),
            'historical_data_modified':False,'core_target_objects_reused':False}


def relocate_new_configuration(logical, storage):
    """Bind the just-created configuration before activating its owned copy."""
    physical=Path(storage['physical_build'])
    assert not logical.is_symlink() and logical.is_dir()
    before=source_snapshot(logical)
    shutil.copytree(logical,physical,symlinks=True)
    assert source_snapshot(physical)==before, 'new configuration copy differs'
    backup=logical.with_name(logical.name+'.configuration-only')
    assert not backup.exists()
    logical.rename(backup)
    logical.symlink_to(physical,target_is_directory=True)
    assert source_snapshot(logical)==before and source_snapshot(backup)==before
    storage.update(physical_build_active=True,logical_build=str(logical),
                   preserved_configuration=str(backup),configuration=before)


def prepared_source(private, path, expected, patches):
    path=Path(path).resolve()
    run_roots=[root/private.name/'runs' for root in workspace.allowed_roots()]
    assert any(path.is_relative_to(root) for root in run_roots) and path.name=='core.json'
    assert sha(path)==expected, 'prepared source producer receipt hash'
    prior=json.loads(path.read_text());label=path.parent.name
    assert re.fullmatch(r'[A-Za-z0-9_-]+',label)
    src=Path(prior.get('build',{}).get('source_tree',str(private/'src'/('darling-'+label))))
    source_roots=[root/private.name/'src' for root in workspace.allowed_roots()]
    assert any(src.is_relative_to(root) for root in source_roots) and src.resolve()==src
    receipt=Path(prior.get('patch_receipt') or prior['prepared_source']['patch_receipt'])
    assert any(receipt.is_relative_to(root) for root in run_roots) and receipt.name=='hello-patches.json'
    assert any(receipt.resolve().is_relative_to(root) for root in run_roots)
    if prior.get('patch_receipt_sha256'):assert sha(receipt)==prior['patch_receipt_sha256']
    elif prior.get('prepared_source',{}).get('patch_receipt')==str(receipt):assert sha(receipt)==prior['prepared_source']['patch_receipt_sha256']
    r=json.loads(receipt.read_text());assert r['source_tree']==str(src)
    identity=lambda rows:[(p['repo'],p['sha256']) for p in rows]
    assert identity(prior['effective_patches'])==identity(patches[:len(prior['effective_patches'])])==identity(r['applied_after_core_build_source'])
    if prior.get('prepared_source',{}).get('files_proof'):
        proof=prior['prepared_source']['files_proof'];assert sha(proof['path'])==proof['sha256']
        assert source_snapshot(src)==json.loads(Path(proof['path']).read_text()), 'prepared source differs from its compiled binding'
    for rel, binding in r['repos'].items():
        diff=subprocess.check_output(['git','diff'],cwd=src/rel)
        assert hashlib.sha256(diff).hexdigest()==binding['worktree_diff_sha256'], 'prepared source diff changed: '+rel
    for item in r['applied_after_core_build_source']:
        assert subprocess.check_output(['git','rev-parse','HEAD'],cwd=src/item['repo']).decode().strip()==item['repo_head']
    return src, {'producer':str(path),'producer_sha256':expected,'patch_receipt':str(receipt),
                 'patch_receipt_sha256':sha(receipt),'source_label':label,
                 'source_owner_directory':str(src.parent),
                 'new_output_owner_directory':str(private),
                 'extension':patches[len(prior['effective_patches']):],
                 'credit':'Authenticated prepared source only; fresh configure and all six target builds; no compiler objects reused.'}


def extend_prepared_source(source, target, patches, receipt_path, old_receipt, metadata_root=None, expected_files=None):
    """Share immutable bytes; detach every changed path before applying a patch."""
    transport={"hardlinked_files":0,"copied_files":0,"copied_bytes":0}
    def clone_file(src,dst):
        parts=Path(src).relative_to(source).parts
        if '.git' in parts and 'objects' not in parts[parts.index('.git')+1:]:
            return shutil.copy2(src,dst)
        try:
            os.link(src,dst);transport['hardlinked_files']+=1
        except OSError as error:
            if error.errno!=errno.EXDEV:raise
            shutil.copy2(src,dst);transport['copied_files']+=1
            transport['copied_bytes']+=Path(src).stat().st_size
        return dst
    metadata=[]
    def private_git(directory, names):
        if metadata_root is None or '.git' not in names:return set()
        original=Path(directory)/'.git'
        assert original.is_dir(), 'prepared source Git metadata must be a directory'
        relative=Path(directory).relative_to(source)
        owned=metadata_root/relative/'.git'
        assert not owned.exists() and not owned.is_symlink()
        def omit_objects(parent, entries):
            return {'objects'} if Path(parent)==original and 'objects' in entries else set()
        shutil.copytree(original,owned,symlinks=True,ignore=omit_objects)
        objects=original/'objects'
        if objects.exists():(owned/'objects').symlink_to(objects.resolve(),target_is_directory=True)
        metadata.append({'worktree':str(target/relative),'owned_git':str(owned),
                         'immutable_objects':str(objects.resolve()) if objects.exists() else None})
        return {'.git'}
    shutil.copytree(source,target,symlinks=True,copy_function=clone_file,ignore=private_git)
    for entry in metadata:
        (Path(entry['worktree'])/'.git').symlink_to(entry['owned_git'],target_is_directory=True)
    if expected_files is not None:
        assert source_snapshot(target)==expected_files, 'new source transport differs before patching'
    applied=list(old_receipt['applied_after_core_build_source'])
    detached=[]
    for patch in patches:
        text=Path(patch['file']).read_text();assert sha(patch['file'])==patch['sha256']
        names=[line[6:] for line in text.splitlines() if line.startswith('+++ b/')]
        assert names and not any(line.startswith(('rename ','copy ','+++ /dev/null')) for line in text.splitlines())
        root=target/patch['repo'];assert root.resolve().is_relative_to(target)
        for name in sorted(set(names)):
            rel=Path(name);assert not rel.is_absolute() and '..' not in rel.parts
            path=root/rel;assert path.resolve().is_relative_to(target)
            for parent in path.parents:
                if parent==target:break
                assert not parent.is_symlink(), 'patch parent is a source symlink'
            if path.exists():
                assert path.is_file() and not path.is_symlink()
                tmp=path.with_name(path.name+'.owned-cow-'+str(os.getpid()));assert not tmp.exists()
                shutil.copy2(path,tmp);os.replace(tmp,path)
                original=source/patch['repo']/rel
                assert not original.exists() or path.stat().st_ino!=original.stat().st_ino
            detached.append(str(path.relative_to(target)))
        subprocess.run(['git','apply','--check',patch['file']],cwd=root,check=True)
        subprocess.run(['git','apply',patch['file']],cwd=root,check=True)
        applied.append({**patch,'repo_head':subprocess.check_output(['git','rev-parse','HEAD'],cwd=root).decode().strip()})
    repos={}
    for rel in sorted({p['repo'] for p in applied}):
        diff=subprocess.check_output(['git','diff'],cwd=target/rel)
        repos[rel]={'worktree_diff_sha256':hashlib.sha256(diff).hexdigest(),
                    'diffstat':subprocess.check_output(['git','diff','--stat'],cwd=target/rel).decode().strip()}
    receipt={'source_tree':str(target),'applied_after_core_build_source':applied,'repos':repos,
             'derived_from':str(source),'source_transport':transport,'source_sharing':'Unchanged bytes share inodes on one filesystem or are copied across validated owners. The complete new file/mode/link/hash manifest is compared before patching. Git metadata and extension targets are owned copies; build writes are guarded outside both sources.',
             'detached_extension_paths':detached,'sharing_metadata_note':'Creating hard links changes link counts/ctime; bytes, modes, symlink text and original paths are preserved and rechecked.'}
    if metadata_root is not None:receipt['owned_git_metadata']=metadata
    receipt_path.write_text(json.dumps(receipt,indent=2)+'\n')
    return target


def main(*, here=HERE, private=PRIVATE, kind='arm-cpu-query-core-build'):
    here=Path(here).resolve();private=workspace.redirect_private(private)
    assert private.is_relative_to(workspace.output_root())
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--label',required=True)
    ap.add_argument('--build-output-root',type=Path);ap.add_argument('--prepared-source-record',type=Path);ap.add_argument('--prepared-source-sha256');args=ap.parse_args()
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
    run=private/'runs'/args.label
    physical_run=None
    if args.build_output_root:
        assert args.build_output_root in workspace.allowed_roots() and args.build_output_root not in (workspace.LAB,workspace.output_root())
        physical_run=args.build_output_root/private.name/'runs'/args.label
        assert not physical_run.exists() and not physical_run.is_symlink()
        physical_run.parent.mkdir(parents=True,exist_ok=True)
        assert physical_run.parent.resolve()==physical_run.parent
        physical_run.mkdir(mode=0o700)
        run.parent.mkdir(parents=True,exist_ok=True)
        run.symlink_to(physical_run,target_is_directory=True)
    else:run.mkdir(parents=True)
    spec=importlib.util.spec_from_file_location('frozen_hello_build',old/'hello_build.py')
    hb=importlib.util.module_from_spec(spec);spec.loader.exec_module(hb)
    hb.PRIVATE=str(private);hb.LOCK=copy.deepcopy(hb.LOCK)
    for item in patches:
        hb.LOCK['patches'].append({'file':str((here/item['file']).resolve()),'repo':item['repo'],'sha256':item['sha256'],'reason':item.get('reason','Match the existing fixed-argument definition; prevent getcpu from using unrelated live caller registers as output pointers.')})
    record={'kind':kind,'inputs':inputs,'source_commit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=here).decode().strip(),'effective_patches':hb.LOCK['patches'],'status':'building','passed':False}
    (run/'effective-inputs.json').write_text(json.dumps(record,indent=2)+'\n')
    try:
        if args.build_output_root:
            record['output_storage']=configure_output_storage(private,args.label,args.build_output_root)
            record['output_storage'].update(logical_run=str(run),physical_run=str(physical_run),
                run_storage_scope='Only this newly created label; earlier source/evidence paths remain unchanged.')
        proof_dir=Path(record['output_storage']['proof_directory']) if args.build_output_root else run
        hb.check_bootstrap();links=hb.link_shared()
        if args.prepared_source_record is None:
            assert hb.core_build('source','--label',args.label,'--patched')==0
            record['patch_receipt']=hb.apply_patches(args.label,links)
            src=private/'src'/('darling-'+args.label)
        else:
            src,prepared=prepared_source(private,args.prepared_source_record,args.prepared_source_sha256,hb.LOCK['patches'])
            record['prepared_source']=prepared
            old_source=src;old_before=source_snapshot(old_source)
            if prepared['extension']:
                prior_proof=proof_dir/'prior-source-files.json';prior_proof.write_text(json.dumps(old_before,indent=2)+'\n')
                prepared['prior_files_proof']={'path':str(prior_proof),'sha256':sha(prior_proof)}
                receipt=run/'hello-patches.json'
                src=extend_prepared_source(src,private/'src'/('darling-'+args.label),prepared['extension'],receipt,json.loads(Path(prepared['patch_receipt']).read_text()),
                                           proof_dir/'git',expected_files=old_before)
                record['patch_receipt']=str(receipt)
                prepared['derived_source_tree']=str(src)
                assert source_snapshot(old_source)==old_before, 'extension modified historical source'
            before=source_snapshot(src)
            source_proof=proof_dir/'prepared-source-files.json';source_proof.write_text(json.dumps(before,indent=2)+'\n')
            prepared['files_proof']={'path':str(source_proof),'sha256':sha(source_proof),'entries':len(before)}
        if record.get('patch_receipt'):record['patch_receipt_sha256']=sha(record['patch_receipt'])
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
            direct_configure=argv[0]=='configure' and args.build_output_root
            physical=Path(record['output_storage']['physical_build']) if record.get('output_storage') else None
            build_output=physical if record.get('output_storage',{}).get('physical_build_active') else physical.parent if direct_configure else private/'build'
            allowed=[build_output,run,Path(os.environ['TMPDIR'])]
            for root in allowed:root.mkdir(exist_ok=True)
            record['prepared_source']['write_guard']={'source':str(guard),'sha256':sha(guard),'allowed_outputs':list(map(str,allowed))}
            command=[sys.executable,'-B','-I',str(guard)]
            for root in allowed:command+=['--allow-output',str(root)]
            if direct_configure:
                helper=Path(__file__).parent/'configure_output.py'
                command+=['--',sys.executable,'-B','-I',str(helper),'--bootstrap',str(Path(hb.BOOTSTRAP)/'core_build.py'),
                          '--bootstrap-sha256',hb.LOCK['bootstrap']['files']['core_build.py'],
                          '--private',str(private),'--label',args.label,'--physical',str(physical)]
                if '--source-label' in argv:command+=['--source-label',argv[argv.index('--source-label')+1]]
                record['output_storage']['configure_adapter']={'path':str(helper),'sha256':sha(helper),
                    'scope':'Original pinned step_configure code object; only the new build directory join relocates. Source, compiler, profile and limits unchanged.'}
            else:command+=['--',sys.executable,'-I',str(Path(hb.BOOTSTRAP)/'core_build.py'),*argv]
            rc=subprocess.run(command,env=dict(os.environ,ARM_BOOTSTRAP_PRIVATE=str(private))).returncode
            if direct_configure and rc==0:
                logical=private/'build'/args.label
                assert not logical.exists() and not logical.is_symlink() and (physical/'build.ninja').is_file()
                logical.symlink_to(physical,target_is_directory=True)
                record['output_storage'].update(physical_build_active=True,logical_build=str(logical),configured_directly=True)
            return rc
        assert build_step('configure','--label',args.label,*(['--source-label',record['prepared_source']['source_label']] if args.prepared_source_record and not record['prepared_source']['extension'] else []))==0
        build_dir=private/'build'/args.label
        if args.build_output_root:assert build_dir.is_symlink() and build_dir.resolve()==Path(record['output_storage']['physical_build'])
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
        if args.build_output_root:
            for a in artifacts.values():
                a['logical_build_path']=a['path'];a['path']=str(Path(a['path']).resolve())
        for a in artifacts.values():assert sha(a['path'])==a['sha256']
        for a in prior.values():assert sha(a['path'])==a['sha256']
        if args.prepared_source_record:
            assert source_snapshot(src)==before, 'prepared source changed during fresh build'
            assert source_snapshot(old_source)==old_before, 'historical prepared source changed during fresh build'
            assert sha(args.prepared_source_record)==args.prepared_source_sha256
            record['prepared_source']['unchanged_after_build']=True
        record.update(status='built_not_executed',passed=True,build={'label':args.label,'source_tree':str(src),'build_tree':str(build_dir.resolve()),'artifacts':artifacts},inspection={'path':str(inspection[0]),'sha256':sha(inspection[0])},old_core_unchanged=True)
    except BaseException as exc:
        record.update(status='failed',passed=False,error=repr(exc));raise
    finally:
        (run/'core.json').write_text(json.dumps(record,indent=2)+'\n')
        print(json.dumps({'record':str(run/'core.json'),'sha256':sha(run/'core.json'),'passed':record['passed']}),flush=True)
    return 0

if __name__=='__main__':raise SystemExit(main())
