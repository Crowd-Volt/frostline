#!/usr/bin/env python3
"""Static UIKit delta selection and independent, authenticated tree composition."""
import argparse
import collections
import contextlib
import hashlib
import json
import lzma
import os
from pathlib import Path
import plistlib
import stat
import subprocess
import sys

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'arm-inputs'))
import verify_extract as ve
sys.path.insert(0, str(HERE.parent / 'arm-bootstrap'))
import closure

FULL = 'a33d16727f7a2c041e16f80b71f6e6cebc4de5ac88ba9b33536d172daa62b231'
FULL_MANIFEST = '0bd90aa92eb39b568660ac9878b064740f8d26c52a7b67590e4e3a811880bcb9'
BASE = '411636ccb17fe63a95f508d3a6d421c28a5cf1e8c8d924631961b9ee25684912'
PREFIX = 'Contents/Resources/RuntimeRoot/'
HOST = ['/usr/lib/system/libsystem_kernel.dylib',
        '/usr/lib/system/libsystem_platform.dylib',
        '/usr/lib/system/libsystem_pthread.dylib']


def require(test, message):
    if not test:
        raise ve.Reject(message)


def read_json(path):
    return json.loads(Path(path).read_text())


def write_json(path, value):
    with open(path, 'x') as f:
        json.dump(value, f, indent=1, sort_keys=True)
        f.write('\n')


def tool():
    commit = subprocess.check_output(['git', '-C', str(HERE), 'rev-parse', 'HEAD']).decode().strip()
    names = [HERE / 'inputs.py', HERE.parent / 'arm-inputs/verify_extract.py',
             HERE.parent / 'arm-inputs/acquire.py', HERE.parent / 'arm-bootstrap/closure.py',
             HERE.parent / 'arm-bootstrap/macho.py']
    return {'commit': commit, 'files_sha256': {str(p.relative_to(HERE.parent.parent)): ve.sha256_file(p)
                                             for p in names}}


def index(entries):
    result = {}
    for e in entries:
        ve.split_member(e['path'])
        require(e['path'] not in result, 'duplicate manifest path: ' + e['path'])
        result[e['path']] = e
    for p, e in result.items():
        parts = p.split('/')
        for i in range(1, len(parts)):
            require(result.get('/'.join(parts[:i]), {}).get('type') == 'dir', 'unsafe parent: ' + p)
        if e['type'] == 'hardlink':
            require(result.get(e['target'], {}).get('type') == 'file', 'unsafe hardlink: ' + p)
    return result


def full_selected(directory, wanted):
    """Stream the old full manifest; never open its archive or any runtime file."""
    directory = Path(directory)
    require(ve.sha256_file(directory / 'receipt.json') == FULL, 'full receipt pin')
    r = read_json(directory / 'receipt.json')
    require(r['manifest']['sha256'] == FULL_MANIFEST, 'full manifest pin')
    packed = directory / r['manifest']['xz_name']
    require(ve.sha256_file(packed) == r['manifest']['xz_sha256'], 'full compressed manifest pin')
    h, found, trailer = hashlib.sha256(), {}, None
    with lzma.open(packed, 'rb') as f:
        for line in f:
            h.update(line)
            e = json.loads(line)
            if e.get('path') in wanted:
                require(e['path'] not in found, 'duplicate full path')
                found[e['path']] = e
            if e.get('trailer'):
                trailer = e
    require(h.hexdigest() == FULL_MANIFEST and trailer is not None, 'full manifest framing/hash')
    require(set(found) == set(wanted), 'paths absent from full manifest: ' + str(sorted(set(wanted)-set(found))[:10]))
    return r, found, trailer


def same_entry(a, b):
    keys = ['mode', 'uid', 'gid', 'mtime_ns']
    if a['type'] in ('file', 'hardlink') and b['type'] in ('file', 'hardlink'):
        keys += ['size', 'sha256']
    else:
        keys += ['type', 'target']
    return all(a.get(k) == b.get(k) for k in keys)


def same_source(a, b):
    """A remounted APFS volume may receive a different /dev/diskNs1 name.

    Everything else, including all identity plist hashes/content, mountpoint,
    sealed/read-only flags and bundle path, must still be exactly identical.
    Both device observations remain in the original unmodified receipts.
    """
    def stable(value):
        result = dict(value)
        result['mount'] = {k:v for k,v in value['mount'].items() if k != 'device'}
        return result
    return stable(a) == stable(b) and {'apfs','sealed','read-only'} <= set(b['mount']['options'])


def plan(args):
    out = Path(args.out)
    out.mkdir(mode=0o700)  # new directory only
    br, _, _, be, bt = ve.load_transfer(args.base, BASE)
    base = index(be)
    c = read_json(args.closure)
    require(c['kind'] == 'simruntime-load-closure' and c['complete'], 'incomplete closure')
    require(c['host_provided_declared'] == HOST and not c['host_provided_unused'], 'host exceptions changed')
    require(not [p for p in c['problems'] if p['status'] != 'weak-missing'], 'strong closure miss')
    root = closure.Root(c['root'])
    members = {x['path']: x for x in c['subset_members'] if x['path'] not in base}
    resources, missing_info = [], []
    framework_dirs = set()
    for img in c['images']:
        parts = img['file'].split('/')
        for i, part in enumerate(parts):
            if part.endswith('.framework'):
                framework_dirs.add('/'.join(parts[:i+1]))
    for framework in sorted(framework_dirs):
        p = framework + '/Info.plist'
        res = root.resolve('/' + p)
        if res['status'] == 'missing':
            missing_info.append(p)
            continue
        require(res['status'] == 'found', 'unsafe framework Info.plist: ' + p)
        raw = (Path(root.root) / res['file']).read_bytes()
        info = plistlib.loads(raw)
        resources.append({'requested': p, 'file': res['file'], 'chain': res['chain'],
                          'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw),
                          'bundle_identifier': info.get('CFBundleIdentifier'),
                          'bundle_executable': info.get('CFBundleExecutable'),
                          'bundle_version': info.get('CFBundleVersion')})
        for rel in [x['link'] for x in res['chain']] + [res['file']]:
            path = PREFIX + rel
            if path not in base:
                members.setdefault(path, {'path': path, 'tier': 'framework-info-metadata'})
    wanted = set(base)
    # The exporter always includes these four identity files; they are declared overlaps.
    for p in list(members) + list(base):
        parts = ve.split_member(p)
        wanted.update('/'.join(parts[:i]) for i in range(1, len(parts)+1))
    fr, selected, ft = full_selected(args.full, wanted)
    require(br['source'] == fr['source'], 'base/full source identity mismatch')
    require(bt['root'] == ft['root'], 'base/full bundle root metadata mismatch')
    for p, e in base.items():
        require(same_entry(e, selected[p]), 'base/full mismatch: ' + p)
    for img in c['images']:
        e = selected[PREFIX + img['file']]
        require(e['sha256'] == img['sha256'] and e['size'] == img['bytes'], 'image/full mismatch: ' + img['file'])
    for info in resources:
        e = selected[PREFIX + info['file']]
        require(e['sha256'] == info['sha256'] and e['size'] == info['bytes'], 'Info/full mismatch')
    # Preserve all original load metadata, but explicitly select only delta members for acquire.py.
    selection = dict(c, subset_members=list(members.values()))
    selection['selection_scope'] = 'DELTA only: complete refers to load graph; subset_members omits authenticated base members'
    selection['complete_load_closure_sha256'] = ve.sha256_file(args.closure)
    selection['base_receipt_sha256'] = BASE
    selection['resources_included'] = resources
    write_json(out / 'delta-selection.json', selection)
    additions = [selected[p] for p in sorted(set(selected)-set(base))]
    images = [x for x in c['images'] if PREFIX+x['file'] not in base]
    result = {'kind': 'ui-runtime-delta-plan', 'schema': 1, 'created_utc': ve.utc_now(), 'tool': tool(),
              'source': fr['source'], 'full_receipt_sha256': FULL, 'full_manifest_sha256': FULL_MANIFEST,
              'base_receipt_sha256': BASE, 'base_manifest_sha256': br['manifest']['sha256'],
              'load_closure_sha256': ve.sha256_file(args.closure), 'delta_selection_sha256': ve.sha256_file(out/'delta-selection.json'),
              'base_entries': len(be), 'combined_entries': len(selected), 'new_images': images,
              'new_image_count': len(images), 'new_image_bytes': sum(x['bytes'] for x in images),
              'additions': additions, 'addition_counts': dict(collections.Counter(e['type'] for e in additions)),
              'addition_file_bytes': sum(e['size'] for e in additions if e['type'] in ('file','hardlink')),
              'resources_included': resources, 'missing_framework_info': missing_info,
              'strong_missing': [], 'weak_missing': c['problems'], 'host_provided': HOST,
              'resource_qualification': 'Only selected framework Info.plists; no dynamic-open, font, asset, service, dlopen or future resource closure is claimed.',
              'base_core': {p:e for p,e in base.items() if p in (PREFIX+'usr/lib/dyld_sim', PREFIX+'usr/lib/system/libdyld.dylib')},
              'full_root_metadata': ft['root']}
    write_json(out / 'plan.json', result)
    print(json.dumps({k:result[k] for k in ('new_image_count','new_image_bytes','addition_counts','addition_file_bytes','combined_entries','strong_missing')}), flush=True)


@contextlib.contextmanager
def source_file(root, path):
    """Read a file beneath a verified tree with no symlinks in any component."""
    parts = ve.split_member(path)
    fd = os.open(root, ve.DIR_FLAGS)
    try:
        for p in parts[:-1]:
            new = os.open(p, ve.DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = new
        file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
        with os.fdopen(file_fd, 'rb') as f:
            require(stat.S_ISREG(os.fstat(f.fileno()).st_mode), 'source not regular: ' + path)
            yield f
    finally:
        os.close(fd)


def compose(args):
    dest = Path(args.dest)
    dest.mkdir(mode=0o700)
    br, _, _, be, bt = ve.load_transfer(args.base, BASE)
    dr, dh, _, de, dt = ve.load_transfer(args.delta, args.delta_receipt)
    planned = read_json(args.plan)
    require(planned['base_receipt_sha256'] == BASE and planned['full_manifest_sha256'] == FULL_MANIFEST,
            'plan acquisition pins')
    require(ve.sha256_file(Path(args.delta)/'closure.json') == planned['delta_selection_sha256'],
            'delta selection differs from plan')
    require(dr['extras'] == [{'name':'closure.json','sha256':planned['delta_selection_sha256']}],
            'delta receipt selection binding')
    base, delta = index(be), index(de)
    require(same_source(br['source'], dr['source']), 'base/delta source mismatch')
    require(bt['root'] == dt['root'], 'base/delta root metadata mismatch')
    for r in (br, dr):
        require(r['subset_of']['receipt_sha256'] == FULL and r['subset_of']['manifest_sha256'] == FULL_MANIFEST
                and r['subset_of']['all_match'], 'full acquisition binding missing')
    union, sources, overlaps = dict(base), {p:'base' for p in base}, []
    for p, e in delta.items():
        if p in union:
            require(e == union[p], 'duplicate path conflict: ' + p)
            overlaps.append({'path':p, 'source':'base+delta', 'identity':'identical manifest entry'})
        else:
            union[p], sources[p] = e, 'delta'
    require(set(union) == set(base) | {e['path'] for e in planned['additions']}, 'union differs from planned additions')
    fr, full, ft = full_selected(args.full, set(union))
    require(fr['source'] == br['source'] and ft['root'] == bt['root'], 'full source/root mismatch')
    for p, e in union.items():
        require(same_entry(e, full[p]), 'union/full mismatch: ' + p)
    entries = list(base.values()) + [e for p,e in delta.items() if p not in base]
    index(entries)
    for label, tree, es, trailer in [('base',args.base_tree,be,bt), ('delta',args.delta_tree,de,dt)]:
        check = ve.verify_tree(tree, es, trailer)
        write_json(dest / (label+'-before.json'), check)
        require(check['pass'], label+' verification failed before copy')
    print('authenticated base and delta; independently copying new root', flush=True)
    made = ve.SafeTree(str(dest/'simruntime'))
    try:
        for e in entries:
            p, kind = e['path'], e['type']
            parts = ve.split_member(p)
            if kind == 'dir':
                made.mkdir(parts,e['mode'],e['mtime_ns'])
            elif kind == 'file':
                root = args.base_tree if sources[p]=='base' else args.delta_tree
                with source_file(root,p) as f:
                    digest = made.write_file(parts,f,e['size'],e['mode'],e['mtime_ns'])
                    require(not f.read(1) and digest == e['sha256'], 'copy hash mismatch: '+p)
            elif kind == 'symlink':
                made.symlink(parts,e['target'],e['mtime_ns'])
            elif kind == 'hardlink':
                made.hardlink(parts,ve.split_member(e['target']))
        made.finish(bt['root']['mode'],bt['root']['mtime_ns'])
    except BaseException:
        # Preserve incomplete output for diagnosis; never retry into this directory.
        raise
    checks = {}
    for label, tree, es, trailer in [('base',args.base_tree,be,bt), ('delta',args.delta_tree,de,dt),
                                     ('combined',str(dest/'simruntime'),entries,bt)]:
        check = ve.verify_tree(tree,es,trailer)
        write_json(dest/(label+'-after.json'),check)
        require(check['pass'],label+' verification failed after copy')
        checks[label] = ve.sha256_file(dest/(label+'-after.json'))
    shared = []
    for p,e in base.items():
        if e['type'] not in ('file','hardlink'):
            continue
        a,b = os.lstat(Path(args.base_tree)/p),os.lstat(dest/'simruntime'/p)
        if (a.st_dev,a.st_ino)==(b.st_dev,b.st_ino):shared.append(p)
    require(not shared,'new tree shares original base inodes')
    manifest = dest/'manifest.jsonl'
    with open(manifest,'x') as f:
        f.write(json.dumps({'schema':1,'kind':'ui-runtime-combined-manifest','base_receipt_sha256':BASE,
                            'delta_receipt_sha256':dh},sort_keys=True)+'\n')
        for e in entries:f.write(json.dumps(e,sort_keys=True)+'\n')
        f.write(json.dumps({'trailer':True,'root':bt['root'],'excluded_contents':[],
                            'counts':dict(collections.Counter(e['type'] for e in entries))},sort_keys=True)+'\n')
    additions = [dict(e,declared_source='delta') for p,e in delta.items() if p not in base]
    write_json(dest/'additions.json',additions)
    write_json(dest/'overlaps.json',overlaps)
    receipt = {'schema':1,'kind':'ui-runtime-diagnostic-input-composition','created_utc':ve.utc_now(),'tool':tool(),
               'source':br['source'],'full_receipt_sha256':FULL,'full_manifest_sha256':FULL_MANIFEST,
               'source_mount_observations':{'base':br['source']['mount'],'delta':dr['source']['mount']},
               'source_identity_comparison':'All source fields identical except the ephemeral mount.device name; all selected entries independently bound to the same full manifest.',
               'plan_sha256':ve.sha256_file(args.plan),'load_closure_sha256':planned['load_closure_sha256'],
               'base':{'transfer':os.path.abspath(args.base),'tree':os.path.abspath(args.base_tree),
                       'receipt_sha256':BASE,'manifest_sha256':br['manifest']['sha256']},
               'delta':{'transfer':os.path.abspath(args.delta),'tree':os.path.abspath(args.delta_tree),
                        'receipt_sha256':dh,'manifest_sha256':dr['manifest']['sha256']},
               'manifest_sha256':ve.sha256_file(manifest),'manifest_entries':len(entries),
               'counts':dict(collections.Counter(e['type'] for e in entries)),
               'file_bytes':sum(e['size'] for e in entries if e['type'] in ('file','hardlink')),
               'tree':str((dest/'simruntime').resolve()),'runtime_root':str((dest/'simruntime'/PREFIX).resolve()),
               'addition_entries':len(additions),'additions_sha256':ve.sha256_file(dest/'additions.json'),
               'declared_identical_overlaps_sha256':ve.sha256_file(dest/'overlaps.json'),
               'verification_files_sha256':checks,'shared_base_file_inodes':0,
               'base_core_unchanged':{p:base[p]['sha256'] for p in base if p in
                                      (PREFIX+'usr/lib/dyld_sim',PREFIX+'usr/lib/system/libdyld.dylib')},
               'qualification':'NEW diagnostic input root; no prior runtime qualification or execution is asserted.',
               'resources':'Framework Info.plists only; runtime-open/font/assets/dlopen coverage unmeasured.',
               'execution':'none: copies, hashes, static metadata only'}
    write_json(dest/'receipt.json',receipt)
    os.chmod(dest,0o555)
    print(json.dumps({'receipt_sha256':ve.sha256_file(dest/'receipt.json'),**receipt}),flush=True)


def verify(args):
    directory = Path(args.directory)
    require(ve.sha256_file(directory/'receipt.json')==args.receipt,'combined receipt pin')
    r = read_json(directory/'receipt.json')
    require(ve.sha256_file(directory/'manifest.jsonl')==r['manifest_sha256'],'combined manifest pin')
    lines = (directory/'manifest.jsonl').read_text().splitlines()
    header, entries, trailer = json.loads(lines[0]),[json.loads(x) for x in lines[1:-1]],json.loads(lines[-1])
    require(header['kind']=='ui-runtime-combined-manifest' and trailer['trailer'],'combined framing')
    index(entries)
    require(len(entries)==r['manifest_entries'],'combined manifest entry count')
    result = ve.verify_tree(str(directory/'simruntime'),entries,trailer)
    result.update(receipt_sha256=args.receipt,manifest_sha256=r['manifest_sha256'],tool=tool())
    write_json(args.out,result)
    print(json.dumps(result),flush=True)
    require(result['pass'],'combined tree verification failed')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    s=p.add_subparsers(dest='command',required=True)
    a=s.add_parser('plan')
    for name in ('base','full','closure','out'):a.add_argument('--'+name,required=True)
    a=s.add_parser('compose')
    for name in ('base','full','delta','base-tree','delta-tree','delta-receipt','plan','dest'):a.add_argument('--'+name,required=True)
    a=s.add_parser('verify')
    for name in ('directory','receipt','out'):a.add_argument('--'+name,required=True)
    args=p.parse_args()
    try:
        {'plan':plan,'compose':compose,'verify':verify}[args.command](args)
    except ve.Reject as e:
        print('REJECTED: '+str(e),file=sys.stderr)
        return 2
    return 0


if __name__=='__main__':
    sys.exit(main())
