#!/usr/bin/env python3
"""lab 3 0223: build the kit's host-native helpers once, at kit build time, so a user's box runs no C compiler.

Two helpers were compiled with the box's gcc:
  * the private DNS-SD daemon (mDNSResponder, arm-dnssd/build.py): once per state on the first launch (lab 4 L4-0054 template,
    relocated per launch). MEASURED v33: host gcc x19, cc1 x18, ld x1 on a fresh state's first launch;
  * the LZFSE decoder (frostline_stream.lzfse_library): once per setup, for the download path (falls back to the slower
    vendored path without gcc).

This tool runs both builds exactly as the box would (the unchanged build.py; the same gcc argv as lzfse_library) and stores
the results in the kit:

  KIT/prebuilt-dnssd/<kit_key>/   bin/mdnsd, build.json, template.json, step logs     (dnssd_reuse.py --kit-store)
  KIT/prebuilt-native/lzfse-<commit12>-<machine>/liblzfse-decode.so + meta.json        (frostline_stream.lzfse_library)
  KIT/prebuilt-native/flmsl-plugin-<src12>-<machine>/flmsl-plugin.so + meta.json     (flmsl_service.kit_plugin)

The MSL compiler's LLVM pass plugin is built here too, against the kit host's pinned LLVM 19 (install.sh LLVM_PIN): flmslc runs
outside the guest's Landlock domain, so it loads the plugin only from the root-owned kit, checked against meta.json's digest,
never from a directory the guest can write (it used to be built into the guest-writable MSL cache).

DNS-SD paths are C-string constants. The template is built at fixed-length *slot* paths, the longest prefix whose socket path
still fits sun_path (107 bytes): a launch writes its own shorter prefix into the slot padded with '/' (dnssd_reuse.relocate),
which names the same file. The slot root is a fixed path and SOURCE_DATE_EPOCH is fixed, so two builds on one host give the
same bytes (checked with --twice). Each output records its argv, the digest of every input, the kit host's compiler
(path, sha256, version) and the newest glibc symbol version the binary needs (dnssd_reuse refuses an older box).

  kit_native_prebuilt.py --home KIT [--dnssd-archive A] [--lzfse-archive B] [--twice]
Archives default to the pinned URLs (sha256-checked)."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dnssd_reuse  # noqa: E402
import frostline_stream as FS  # noqa: E402

SUN_PATH_MAX = 107                       # bytes, excluding the NUL
SOCKET_SUFFIX = '/var/run/mDNSResponder'
PREFIX_SLOT = SUN_PATH_MAX - len(SOCKET_SUFFIX)          # 85
ROOT_SLOT = PREFIX_SLOT - len('/dn-00000000/p')           # 71
TOKEN = 'dn-00000000'
SOURCE_DATE_EPOCH = '1767225600'         # 2026-01-01T00:00:00Z: fixed __DATE__/__TIME__ (gcc honours SOURCE_DATE_EPOCH)
LOCK = '/tmp/.frostline-kit-native.lock'


def sha(p):
    return dnssd_reuse.sha(p)


def slot_root():
    base = '/tmp/frostline-dnssd-kit-slot-'
    return base + 'x' * (ROOT_SLOT - len(base))


def toolchain(cc):
    p = Path(shutil.which(cc)).resolve()
    v = subprocess.run([str(p), '--version'], capture_output=True, text=True).stdout.splitlines()[0]
    return {'path': str(p), 'sha256': sha(p), 'version': v}


def glibc_min(binary):
    out = subprocess.run(['objdump', '-T', str(binary)], capture_output=True, text=True, check=True).stdout
    vers = {tuple(map(int, m.split('.'))) for m in re.findall(r'GLIBC_([0-9]+(?:\.[0-9]+)+)', out)}
    return '.'.join(map(str, max(vers))) if vers else '0'


def fetch(url, digest, size, dest):
    req = urllib.request.Request(url, headers={'User-Agent': 'frostline-kit-build'})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, 'wb') as f:
        f.write(r.read(size + 1))
    assert sha(dest) == digest, 'pinned archive digest differs: ' + url
    return dest


def build_dnssd_once(build_py, archive):
    root = Path(slot_root())
    assert len(str(root)) == ROOT_SLOT
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(mode=0o700)
    os.chmod(root, 0o700)
    prefix = root / TOKEN / 'p'
    out = root / 'arm-dnssd' / ('task7-' + TOKEN) / 'product'
    assert len(str(prefix)) == PREFIX_SLOT and len(str(prefix / SOCKET_SUFFIX.lstrip('/'))) == SUN_PATH_MAX
    prefix.mkdir(parents=True, mode=0o700)
    env = dict(os.environ, ARM_RUNTIME_OUTPUT_ROOT=str(root), SOURCE_DATE_EPOCH=SOURCE_DATE_EPOCH, LC_ALL='C', TZ='UTC')
    env.pop('FROSTLINE_APP_CPUS', None)
    # umask 022 whatever the caller's: build.py records the mode of every source file in build.json, and the two files it
    # patches with `git apply` are written under the umask, so a kit built under the lab's 002 (0664) differed from one built
    # under 022 (0644) (release-driver round 4, MEASURED 2026-11-20 on a clone of the main lab: the only kit member that moved)
    p = subprocess.run([sys.executable, '-B', str(build_py), '--out', str(out), '--prefix', str(prefix), '--archive', str(archive)],
                       capture_output=True, text=True, timeout=900, env=env, umask=0o022)
    record = json.loads((out / 'build.json').read_text())
    assert p.returncode == 0 and record.get('passed') is True and record.get('status') == 'Linux-built-not-executed', \
        'DNS-SD build failed: ' + p.stderr[-600:] + json.dumps(record.get('errors'))
    return root, prefix, out, record


def build_dnssd(home, archive, twice):
    build_py = home / 'frostline/runtime/arm-dnssd/build.py'
    kkey, kdoc = dnssd_reuse.kit_key(build_py)
    store = home / 'prebuilt-dnssd'
    dest = store / kkey
    root, prefix, out, record = build_dnssd_once(build_py, archive)
    binary_sha = sha(out / 'bin/mdnsd')
    repro = None
    if twice:
        keep = Path(tempfile.mkdtemp(prefix='kitdnssd-'))
        shutil.copy2(out / 'bin/mdnsd', keep / 'mdnsd')
        shutil.rmtree(root)
        root, prefix, out, record = build_dnssd_once(build_py, archive)
        repro = sha(out / 'bin/mdnsd') == binary_sha
        shutil.rmtree(keep)
        assert repro, 'two DNS-SD kit builds differ'
    if dest.exists():
        shutil.rmtree(dest)
    (dest / 'bin').mkdir(parents=True)
    shutil.copy2(out / 'bin/mdnsd', dest / 'bin/mdnsd')
    for log in sorted(out.glob('*.std*')):
        shutil.copy2(log, dest / log.name)
    meta = {'slot': True, 'slot_root': str(root), 'template_prefix': str(prefix), 'template_out': str(out), 'token': TOKEN,
            'key': kdoc, 'kit_key': kkey, 'binary_sha256': binary_sha,
            'kit': {'step': 'dnssd-template', 'argv': ['build.py', '--out', str(out), '--prefix', str(prefix), '--archive', '<pinned>'],
                    'inputs': {'build.py': sha(build_py), 'inputs.json': kdoc['inputs'], 'patches': kdoc['patches'],
                               'archive': sha(archive)},
                    'cc': toolchain('cc'), 'make': toolchain('make'), 'glibc_min': glibc_min(out / 'bin/mdnsd'),
                    'source_date_epoch': SOURCE_DATE_EPOCH, 'reproducible_twice': repro}}
    (dest / 'build.json').write_text(json.dumps(record, indent=2) + '\n')
    (dest / 'template.json').write_text(json.dumps(meta, indent=2) + '\n')
    shutil.rmtree(root)
    return {'step': 'dnssd-template', 'kit_key': kkey, 'binary_sha256': binary_sha, 'glibc_min': meta['kit']['glibc_min'],
            'reproducible_twice': repro, 'path': str(dest.relative_to(home))}


def build_lzfse(home, archive):
    name = 'lzfse-' + FS.LZFSE_SRC['commit'][:12] + '-' + os.uname().machine
    dest = home / 'prebuilt-native' / name
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    tmp = Path(tempfile.mkdtemp(prefix='kitlzfse-'))
    try:
        src = tmp / 'src'
        src.mkdir()
        with tarfile.open(archive) as t:
            for n in FS.LZFSE_FILES:
                m = t.getmember('%s/src/%s' % (FS.LZFSE_SRC['root'], n))
                assert m.isfile()
                with t.extractfile(m) as i, open(src / n, 'wb') as o:
                    o.write(i.read())
        cc = toolchain('gcc')
        # canon4.15: relative source names (cwd = src), so no temp path lands in the library's symbols (reproducible kit)
        argv = [cc['path'], '-O2', '-shared', '-fPIC', '-o', str(tmp / 'lib.so')] + [n for n in FS.LZFSE_FILES if n.endswith('.c')]
        subprocess.run(argv, check=True, capture_output=True, text=True, timeout=120, cwd=src,
                       env=dict(os.environ, SOURCE_DATE_EPOCH=SOURCE_DATE_EPOCH, LC_ALL='C'))
        shutil.copy2(tmp / 'lib.so', dest / 'liblzfse-decode.so')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    meta = {'step': 'lzfse-decoder', 'source': FS.LZFSE_SRC, 'archive_sha256': sha(archive), 'cc': cc,
            'argv': ['gcc', '-O2', '-shared', '-fPIC', '-o', 'liblzfse-decode.so', '<pinned src/*.c>'],
            'sha256': sha(dest / 'liblzfse-decode.so'), 'glibc_min': glibc_min(dest / 'liblzfse-decode.so')}
    (dest / 'meta.json').write_text(json.dumps(meta, indent=2) + '\n')
    return {'step': 'lzfse-decoder', 'sha256': meta['sha256'], 'path': str(dest.relative_to(home))}


def build_flmsl_plugin(home: Path, twice: bool) -> dict:
    src = home / 'frostline/runtime/indium-metal/msl/flmsl-plugin.cpp'
    src_sha = sha(src)
    dest = home / 'prebuilt-native' / f'flmsl-plugin-{src_sha[:12]}-{os.uname().machine}'
    flags = subprocess.run(['llvm-config-19', '--cxxflags'], capture_output=True, text=True, check=True, timeout=30).stdout.split()
    cxx = toolchain('clang++-19')
    digests = []
    for _ in range(2 if twice else 1):
        tmp = Path(tempfile.mkdtemp(prefix='kitflmsl-'))
        try:
            shutil.copy2(src, tmp / 'flmsl-plugin.cpp')
            # relative names (cwd = tmp), so no temp path lands in the library (reproducible kit)
            subprocess.run([cxx['path'], '-shared', '-fPIC', '-O2', *flags, 'flmsl-plugin.cpp', '-o', 'flmsl-plugin.so'], check=True,
                           capture_output=True, text=True, timeout=900, cwd=tmp, env=dict(os.environ, SOURCE_DATE_EPOCH=SOURCE_DATE_EPOCH, LC_ALL='C'))
            digests.append(sha(tmp / 'flmsl-plugin.so'))
            if dest.exists():
                shutil.rmtree(dest)
            dest.mkdir(parents=True)
            shutil.copy2(tmp / 'flmsl-plugin.so', dest / 'flmsl-plugin.so')
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    assert len(set(digests)) == 1, 'two flmsl plugin kit builds differ'
    llvm = subprocess.run(['llvm-config-19', '--version'], capture_output=True, text=True, check=True, timeout=30).stdout.strip()
    meta = {'step': 'flmsl-plugin', 'source_sha256': src_sha, 'sha256': digests[0], 'llvm': llvm, 'cxx': cxx,
            'argv': ['clang++-19', '-shared', '-fPIC', '-O2', '$(llvm-config-19 --cxxflags)', 'flmsl-plugin.cpp', '-o', 'flmsl-plugin.so'],
            'glibc_min': glibc_min(dest / 'flmsl-plugin.so'), 'reproducible_twice': True if twice else None}
    (dest / 'meta.json').write_text(json.dumps(meta, indent=2) + '\n')
    return {'step': 'flmsl-plugin', 'sha256': meta['sha256'], 'llvm': llvm, 'path': str(dest.relative_to(home))}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--home', type=Path, required=True, help='the kit tree (FROSTLINE_HOME layout)')
    ap.add_argument('--dnssd-archive', type=Path)
    ap.add_argument('--lzfse-archive', type=Path)
    ap.add_argument('--twice', action='store_true', help='build DNS-SD twice and require identical bytes')
    ap.add_argument('--skip-lzfse', action='store_true')
    args = ap.parse_args()
    assert os.uname().machine == 'aarch64' and os.getuid() != 0
    home = args.home.resolve()
    with open(LOCK, 'w') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        work = Path(tempfile.mkdtemp(prefix='kitnative-'))
        try:
            inputs = json.loads((home / 'frostline/runtime/arm-dnssd/inputs.json').read_text())['upstream']
            da = args.dnssd_archive or fetch(inputs['archive_url'], inputs['archive_sha256'], inputs['archive_bytes'], work / 'mdns.tgz')
            assert sha(da) == inputs['archive_sha256']
            rows = [build_dnssd(home, da, args.twice)]
            if not args.skip_lzfse:
                la = args.lzfse_archive or fetch(FS.LZFSE_SRC['url'], FS.LZFSE_SRC['sha256'], FS.LZFSE_SRC['bytes'], work / 'lzfse.tgz')
                assert sha(la) == FS.LZFSE_SRC['sha256']
                rows.append(build_lzfse(home, la))
            rows.append(build_flmsl_plugin(home, args.twice))
        finally:
            shutil.rmtree(work, ignore_errors=True)
    print(json.dumps({'kit_native': rows}, indent=1))


if __name__ == '__main__':
    main()
