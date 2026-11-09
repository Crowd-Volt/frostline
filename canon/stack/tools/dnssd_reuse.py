#!/usr/bin/env python3
"""lab 4 L4-0053: reuse one private DNS-SD build per input generation instead of compiling it for every launch.

Every launch extracted, patched and compiled mDNSResponder (1.8-2.0 s, MEASURED) only because the daemon's Unix
socket and PID paths are compiler constants inside the launch prefix. Those paths always have the same length
(<namespace>/dn-XXXXXXXX/p/var/run/...), and the build output directory likewise (arm-dnssd/task7-dn-XXXXXXXX/product).
So the unchanged build.py builds once for a template prefix and output, and each launch gets that binary with the
template prefix and output strings replaced by its own (same length, counts checked, no template token may remain).

MEASURED lab 4: a template build relocated to another prefix equals that prefix's fresh build except for the
__DATE__/__TIME__ string and the GNU build-id derived from it; two fresh builds differ in exactly those bytes too.

  key   sha256 of build.py, inputs.json, every patch it names, the upstream archive, the resolved cc/make binaries and
        their sha256, the prefix/output shapes and the uid; any change builds a new template.
  store STATE/dnssd/<key>/ (protected state root): the template build.json, bin/mdnsd and its step logs.

The relocated build.json is the template's with the paths replaced, the binary's new sha256 and a 'relocated' block
naming the template. The runner's existing admission (fresh empty owned namespace, status Linux-built-not-executed,
daemon never started, binary sha256) is unchanged. FROSTLINE_DNSSD_REUSE=off in run.sh restores the per-launch build.

  dnssd_reuse.py --build-py B --archive A --out OUT --prefix PREFIX --state STATE
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def generation_key(build_py, archive, prefix, out):
    here = Path(build_py).parent
    inputs = json.loads((here / 'inputs.json').read_text())
    patches = [inputs['patch'], *inputs.get('additional_patches', [])]
    tools = {}
    for name in ('cc', 'make'):
        p = Path(shutil.which(name)).resolve()
        tools[str(p)] = sha(p)
    doc = {'version': 1, 'build_py': sha(build_py), 'inputs': sha(here / 'inputs.json'),
           'patches': {p['file']: sha(here / p['file']) for p in patches}, 'archive': sha(archive), 'tools': tools,
           'prefix_shape': [str(Path(prefix).parent.parent), len(str(prefix))],
           'out_shape': [str(Path(out).parent.parent), len(str(out))], 'uid': os.getuid()}
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest(), doc


def build_template(args, home, key_doc):
    prefix, out = Path(args.prefix), Path(args.out)
    token = 'dn-' + secrets.token_hex(4)
    t_ns = prefix.parent.parent / token
    t_prefix = t_ns / 'p'
    t_out = out.parent.parent / ('task7-' + token) / out.name
    assert len(str(t_prefix)) == len(str(prefix)) and len(str(t_out)) == len(str(out)), 'template shape differs'
    t_ns.mkdir(mode=0o700)
    t_prefix.mkdir(mode=0o700)
    staging = home.with_name('.build-%s-%s' % (home.name[:16], secrets.token_hex(4)))
    try:
        p = subprocess.run([sys.executable, '-B', str(args.build_py), '--out', str(t_out), '--prefix', str(t_prefix),
                            '--archive', str(args.archive)], capture_output=True, text=True, timeout=300)
        record = json.loads((t_out / 'build.json').read_text())
        assert p.returncode == 0 and record.get('passed') is True and record.get('status') == 'Linux-built-not-executed', \
            'template build failed: ' + p.stderr[-400:]
        staging.mkdir(mode=0o700)
        (staging / 'bin').mkdir(mode=0o700)
        shutil.copy2(t_out / 'bin/mdnsd', staging / 'bin/mdnsd')
        for log in sorted(t_out.glob('*.std*')):
            shutil.copy2(log, staging / log.name)
        meta = {'template_prefix': str(t_prefix), 'template_out': str(t_out), 'token': token, 'key': key_doc,
                'binary_sha256': record['binary']['sha256'], 'built': time.time()}
        assert sha(staging / 'bin/mdnsd') == meta['binary_sha256']
        (staging / 'build.json').write_text(json.dumps(record, indent=2) + '\n')
        (staging / 'template.json').write_text(json.dumps(meta, indent=2) + '\n')
        try:
            os.rename(staging, home)
        except OSError:   # another launch published this generation first
            shutil.rmtree(staging, ignore_errors=True)
    finally:
        shutil.rmtree(t_ns, ignore_errors=True)
        shutil.rmtree(t_out.parent, ignore_errors=True)


def kit_key(build_py):
    """lab 3 0223: the key of a kit-built template. It names only what decides the binary's source and recipe (build.py,
    inputs.json, every patch, the pinned archive digest, the machine). It reads no compiler and no archive, so a box without
    gcc/make or the archive computes it. The kit host's toolchain is recorded in the template (template.json 'kit')."""
    here = Path(build_py).parent
    inputs = json.loads((here / 'inputs.json').read_text())
    patches = [inputs['patch'], *inputs.get('additional_patches', [])]
    doc = {'version': 'kit-1', 'build_py': sha(build_py), 'inputs': sha(here / 'inputs.json'),
           'patches': {p['file']: sha(here / p['file']) for p in patches},
           'archive': inputs['upstream']['archive_sha256'], 'machine': os.uname().machine}
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest(), doc


def relocate(home, prefix, out, started):
    meta = json.loads((home / 'template.json').read_text())
    record_text = (home / 'build.json').read_text()
    binary = (home / 'bin/mdnsd').read_bytes()
    assert hashlib.sha256(binary).hexdigest() == meta['binary_sha256'], 'stored template binary changed'
    # lab 3 0223: a kit template is built at fixed-length slot paths (the longest prefix whose socket path fits sun_path).
    # A shorter real path is written into the slot followed by '/' padding: 'P' + '////' + '/var/run/mDNSResponder' names the
    # same file (POSIX path resolution collapses repeated slashes), and no string moves or changes length. The build record
    # keeps the real, unpadded paths.
    slot = bool(meta.get('slot'))
    pairs = [(meta['template_prefix'], str(prefix)), (meta['template_out'], str(out))]
    counts = {}
    for old, new in pairs:
        if slot:
            assert len(new) <= len(old), 'path longer than the kit slot: ' + new
            padded = new + '/' * (len(old) - len(new))
        else:
            assert len(old) == len(new)
            padded = new
        counts[old] = binary.count(old.encode())
        assert counts[old] >= 1 or old == meta['template_out'], 'template path not found in binary: ' + old
        binary = binary.replace(old.encode(), padded.encode())
        record_text = record_text.replace(old, new)
    assert meta['token'].encode() not in binary and meta['token'] not in record_text, 'template token remains after relocation'
    if slot:
        assert meta['slot_root'].encode() not in binary, 'kit slot root remains after relocation'
    out = Path(out)
    assert not out.exists() and not out.is_symlink(), 'existing output refused'
    out.mkdir(parents=True, mode=0o700)
    (out / 'tmp').mkdir(mode=0o700)
    (out / 'bin').mkdir(mode=0o700)
    target = out / 'bin/mdnsd'
    with open(target, 'xb') as f:
        f.write(binary)
    os.chmod(target, os.stat(home / 'bin/mdnsd').st_mode & 0o7777)
    for log in sorted(home.glob('*.std*')):
        shutil.copy2(log, out / log.name)
    record = json.loads(record_text)
    assert record['prefix'] == str(prefix) and record['physical_uds'] == str(Path(prefix) / 'var/run/mDNSResponder')
    record['binary'] = {'path': str(target), 'sha256': sha(target), 'bytes': target.stat().st_size}
    record['relocated'] = {'template': str(home), 'template_binary_sha256': meta['binary_sha256'],
                           'substitutions': {old: [new, counts[old]] for old, new in pairs},
                           'slot_padding': slot,
                           'equivalence': 'fresh-build bytes except __DATE__/__TIME__ and the GNU build-id (MEASURED lab 4)',
                           'seconds': round(time.monotonic() - started, 3)}
    record['seconds'] = time.monotonic() - started
    (out / 'build.json').write_text(json.dumps(record, indent=2) + '\n')
    return record


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for name in ('build-py', 'archive', 'out', 'prefix', 'state'):
        ap.add_argument('--' + name, type=Path, required=True)
    ap.add_argument('--kit-store', type=Path, help='lab 3 0223: the kit\'s prebuilt DNS-SD templates (dnssd_kit_template.py); '
                    'used first, with no compiler, archive or local build')
    args = ap.parse_args()
    started = time.monotonic()
    assert re.fullmatch(r'dn-[0-9a-f]{8}', args.prefix.parent.name) and args.prefix.name == 'p', 'prefix shape'
    assert re.fullmatch(r'task7-dn-[0-9a-f]{8}', args.out.parent.name), 'output shape'
    if args.kit_store is not None and os.environ.get('FROSTLINE_DNSSD_KIT', 'on') != 'off':
        kkey, _ = kit_key(args.build_py)
        khome = args.kit_store / kkey
        if (khome / 'template.json').is_file():
            meta = json.loads((khome / 'template.json').read_text())
            fits = len(str(args.prefix)) <= len(meta['template_prefix']) and len(str(args.out)) <= len(meta['template_out'])
            need = meta.get('kit', {}).get('glibc_min', '0')
            have = (os.confstr('CS_GNU_LIBC_VERSION') or 'glibc 0').split()[-1]
            if tuple(map(int, have.split('.'))) < tuple(map(int, need.split('.'))):
                fits = False
                print('dnssd_reuse: kit template needs glibc %s, this box has %s' % (need, have), file=sys.stderr)
            if fits:
                record = relocate(khome, args.prefix, args.out, started)
                print(json.dumps({'record': str(args.out / 'build.json'), 'sha256': sha(args.out / 'build.json'),
                                  'passed': record['passed'], 'status': record['status'], 'daemon_started': False,
                                  'template_built': False, 'template': 'kit', 'kit_key': kkey,
                                  'seconds': round(time.monotonic() - started, 3)}), flush=True)
                return 0
            print('dnssd_reuse: state path longer than the kit slot; local template', file=sys.stderr)
        else:
            print('dnssd_reuse: no kit template %s; local template' % kkey[:16], file=sys.stderr)
    key, doc = generation_key(args.build_py, args.archive, args.prefix, args.out)
    store = args.state / 'dnssd'
    store.parent.mkdir(mode=0o700, exist_ok=True)   # canon4.12 (lab 4 L4-0060): a new state root is created owner-only, never 0775
    store.mkdir(mode=0o700, exist_ok=True)
    home = store / key
    built = False
    if not (home / 'template.json').is_file():
        build_template(args, home, doc)
        built = True
    record = relocate(home, args.prefix, args.out, started)
    print(json.dumps({'record': str(args.out / 'build.json'), 'sha256': sha(args.out / 'build.json'), 'passed': record['passed'],
                      'status': record['status'], 'daemon_started': False, 'template_built': built,
                      'seconds': round(time.monotonic() - started, 3)}), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
