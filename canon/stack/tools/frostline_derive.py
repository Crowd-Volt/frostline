#!/usr/bin/env python3
"""frostline derive (canon4.10): build this machine's launch inputs from the user's own genuine runtime layer.

  frostline_derive.py [--xctest-platform DIR] [--force]

Reads the kit's derive/<name>/layout.json (Frostline metadata: every entry's path, mode, mtime, size, sha256 and source)
and materialises STATE/derived/<name>: a file comes from the `frostline setup` runtime layer (CACHE/runtimes/...; checked
by sha256 while it is copied), from the kit (Frostline-made files only), or, for additions-xct, from the user's Xcode
iPhoneSimulator platform (--xctest-platform; optional, needed only by `frostline test`). The composed runtime gets this
machine's receipt (its tree path); every other tree reproduces the kit-pinned content receipt byte for byte. It also fetches
the pinned mDNSResponder source archive (Apple open source; sha256-pinned) into CACHE/upstream. Writes STATE/machine.json.
"""
import argparse, contextlib, hashlib, json, os, shutil, stat, sys, time, urllib.request
from pathlib import Path

HOME = Path(os.environ.get('FROSTLINE_HOME') or Path(__file__).resolve().parents[2])
STATE = Path(os.environ.get('FROSTLINE_STATE') or '/var/lib/frostline')
CACHE = Path(os.environ.get('FROSTLINE_CACHE') or STATE / 'cache')
RUNTIME = 'ios-26.5-23F77-arm64'


def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 22), b''):
            h.update(b)
    return h.hexdigest()


def say(**kw):
    print(json.dumps(kw), flush=True)


def copy_checked(src, dst, digest):
    h = hashlib.sha256()
    with open(src, 'rb') as i, open(dst, 'xb') as o:
        for b in iter(lambda: i.read(1 << 22), b''):
            h.update(b)
            o.write(b)
    if h.hexdigest() != digest:
        os.unlink(dst)
        raise SystemExit('derive: %s does not hash as pinned (%s)' % (src, digest))


# canon4.26 (SLIM-PROFILE §1): on a runtime image host (the layer's RuntimeRoot is a mounted read-only squashfs) the composed
# runtime's Mach-O files are relative symlinks into the image instead of 2.76 GB of byte copies (MEASURED: 2,146 files, every
# one a copy of a layer file). The image bytes are kit-pinned (setup --import-image), so the link carries the same bytes; its
# size is checked against the layout here. What must stay a real file stays a copy: every non-Mach-O file (plists and other
# files a reader opens with O_NOFOLLOW, e.g. FeatureFlags), usr/lib (dyld_sim, libdyld, libSystem: the loader and the
# resource view's pinned image copies), the images the resource view copies or authenticates as regular files (SFSymbols,
# CoreUI, UIKitCore), the frameworks DisplayHost maps by their composed path (PROVIDER_PINNED_FRAMEWORKS in
# demoapp-launch/run.py), UIKit (ui-frame-probe hashes it) and P192's sibling-resource images. An unpacked (ext4) layer is never linked: derive output there
# is unchanged. Kill-switch: FROSTLINE_DERIVE_LAYER_LINKS=0 (copies everywhere).
LINK_KEEP = frozenset({
    'System/Library/PrivateFrameworks/SFSymbols.framework/SFSymbols',
    'System/Library/PrivateFrameworks/CoreUI.framework/CoreUI',
    'System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore',
    'System/Library/Frameworks/UIKit.framework/UIKit',   # ui-frame-probe hashes it with UIKitCore
    'System/Library/PrivateFrameworks/BoardServices.framework/BoardServices',
    'System/Library/PrivateFrameworks/UIKitServices.framework/UIKitServices',
    'System/Library/PrivateFrameworks/BaseBoard.framework/BaseBoard',
    'System/Library/PrivateFrameworks/FrontBoardServices.framework/FrontBoardServices',
    'System/Library/PrivateFrameworks/BackBoardServices.framework/BackBoardServices',
    'System/Library/Frameworks/QuartzCore.framework/QuartzCore',
    'System/Library/Frameworks/IOKit.framework/Versions/A/IOKit',
    'System/Library/PrivateFrameworks/GPUCompiler.framework/Libraries/libGPUCompilerUtils.dylib',
})
MACHO_MAGIC = (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe')


def layer_is_image(layer_root):
    """the layer's RuntimeRoot is a squashfs mount point (setup --import-image)"""
    try:
        with open('/proc/self/mountinfo') as f:
            for line in f:
                left, _, right = line.partition(' - ')
                if left.split()[4] == str(layer_root) and right.split()[0] == 'squashfs':
                    return True
    except (OSError, IndexError):
        pass
    return False


def layer_linkable(rel, src):
    """canon4.26: a composed-runtime file (rel below RuntimeRoot) that may be a link into the layer image"""
    if rel in LINK_KEEP or rel.startswith('usr/lib/'):
        return False
    try:
        with open(src, 'rb') as f:
            return f.read(4) in MACHO_MAGIC
    except OSError:
        return False


def build_tree(name, layout, dest, layer_root, xcode=None, link_layer=False, linked=None):
    tmp = dest.with_name('.%s.%d' % (dest.name, os.getpid()))
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    dirs = []
    n = 0
    for e in layout['entries']:
        rel = e.get('p') or e['path']
        kind = e.get('k') or {'dir': 'd', 'file': 'f', 'symlink': 'l'}[e['type']]
        mode = e.get('m') if 'm' in e else stat.S_IMODE(e['mode'])
        mtime = e.get('t_ns') if 't_ns' in e else e['mtime_ns']
        p = tmp / rel
        if kind == 'd':
            p.mkdir(parents=True, exist_ok=True)
            dirs.append((p, mode, mtime))
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        if kind == 'l':
            os.symlink(e['target'], p)
            os.utime(p, ns=(mtime, mtime), follow_symlinks=False)
            continue
        digest = e.get('h') or e['sha256']
        src = e['src']
        if src.startswith('layer:') and link_layer and layer_linkable(src[6:], layer_root / src[6:]):   # canon4.26
            source = layer_root / src[6:]
            size = e.get('s') if 's' in e else e['size']
            if source.stat().st_size != size or not stat.S_ISREG(source.lstat().st_mode):
                raise SystemExit('derive: %s is not the pinned layer file (size)' % source)
            target = os.path.relpath(source, p.parent)
            os.symlink(target, p)
            os.utime(p, ns=(mtime, mtime), follow_symlinks=False)
            if linked is not None:
                linked[rel] = target
            n += 1
            continue
        if src.startswith('layer:'):
            copy_checked(layer_root / src[6:], p, digest)
        elif src == 'kit':
            copy_checked(HOME / 'derive' / name / 'files' / rel, p, digest)
        elif src == 'xcode':
            if xcode is None:
                shutil.rmtree(tmp)
                return False
            if digest not in xcode:   # lab 3 0231: was a bare KeyError traceback
                shutil.rmtree(tmp)
                missing = [x.get('p') or x['path'] for x in layout['entries']
                           if x.get('src') == 'xcode' and (x.get('h') or x['sha256']) not in xcode]
                raise SystemExit('derive: --xctest-platform %s lacks %d of the %d XCTest files this kit pins (they come from '
                                 'Xcode 26.6 (17F113); another Xcode version has other bytes). First missing: %s'
                                 % (xcode.get('_root', '?'), len(missing),
                                    sum(1 for x in layout['entries'] if x.get('src') == 'xcode'), ', '.join(missing[:3])))
            copy_checked(xcode[digest], p, digest)
        else:
            raise SystemExit('derive: unknown source ' + src)
        os.chmod(p, mode)
        os.utime(p, ns=(mtime, mtime))
        n += 1
    for p, mode, mtime in sorted(dirs, key=lambda x: -len(x[0].parts)):
        os.chmod(p, mode | 0o700)   # writable while built; final modes below
    for p, mode, mtime in sorted(dirs, key=lambda x: -len(x[0].parts)):
        os.chmod(p, mode)
        os.utime(p, ns=(mtime, mtime))
    if 'root_mode' in layout:
        os.chmod(tmp, layout['root_mode'])
        os.utime(tmp, ns=(layout['root_t_ns'], layout['root_t_ns']))
    if dest.exists():
        old = dest.with_name('.%s.old.%d' % (dest.name, os.getpid()))
        os.rename(dest, old)
        for q in [old, *old.rglob('*')]:
            if q.is_dir() and not q.is_symlink():
                os.chmod(q, 0o700)
        shutil.rmtree(old)
    os.rename(tmp, dest)
    say(stage='derive', tree=name, files=n, entries=len(layout['entries']))
    return True


def xctest_platform_files(arg, layout):
    """lab 3 0231: {sha256: path} of the user's XCTest files. ARG may be Xcode.app, its Contents/Developer, the
    iPhoneSimulator.platform or that platform's Developer directory. Only files whose size matches a pinned entry are hashed
    (the platform also holds the multi-GB simulator SDK)."""
    root = Path(arg).expanduser().resolve()
    if not os.access(root, os.R_OK | os.X_OK):   # canon4.17: setup runs as the service user (installed kit)
        import getpass
        raise SystemExit('derive: --xctest-platform %s is not readable by the %s user that runs Frostline; copy it where that '
                         'user can read it (for example cp -r %s /var/tmp/) and pass that path' % (arg, getpass.getuser(), arg))
    for rel in ('Contents/Developer/Platforms/iPhoneSimulator.platform/Developer', 'Platforms/iPhoneSimulator.platform/Developer',
                'Developer'):
        if (root / rel / 'Library/Frameworks').is_dir():
            root = root / rel
            break
    if not root.is_dir():
        raise SystemExit('derive: --xctest-platform %s is not a directory' % arg)
    sizes = {e['s'] for e in layout['entries'] if e.get('src') == 'xcode' and 's' in e}
    found = {}
    for p in root.rglob('*'):
        if p.is_file() and not p.is_symlink() and (not sizes or p.stat().st_size in sizes):
            found.setdefault(sha(p), p)
    found['_root'] = str(root)
    return found


def linked_layout(layout, linked):
    """canon4.26: the composed-runtime layout as derived on an image host: each linked file is a symlink entry (the tree
    verifier then checks its link text and mtime; the bytes are the pinned image's)"""
    if not linked:
        return layout
    entries, counts = [], dict(layout['trailer'].get('counts', {}))
    for e in layout['entries']:
        if e['path'] in linked:
            e = {'path': e['path'], 'type': 'symlink', 'target': linked[e['path']], 'mode': 0o120777, 'mtime_ns': e['mtime_ns'],
                 'uid': e.get('uid'), 'gid': e.get('gid'), 'nlink': 1, 'src': e['src'],
                 'layer_file': {'size': e['size'], 'sha256': e['sha256'], 'mode': e['mode']}}
            counts['file'] = counts.get('file', 0) - 1
            counts['symlink'] = counts.get('symlink', 0) + 1
        entries.append(e)
    trailer = dict(layout['trailer'], counts=counts)
    return dict(layout, entries=entries, trailer=trailer, layer_links=len(linked))


def runtime_receipt(dest, layout):
    """This machine's composed-runtime receipt: the lab template with this tree, the kit's verifier sources and the
    reduced manifest (the two simruntime bundle plists are not part of the runtime layer)."""
    lines = [json.dumps(layout['header'], sort_keys=True)]
    for e in layout['entries']:
        lines.append(json.dumps({k: v for k, v in e.items() if k != 'src'}, sort_keys=True))
    lines.append(json.dumps(layout['trailer'], sort_keys=True))
    (dest / 'manifest.jsonl').write_text('\n'.join(lines) + '\n')
    r = json.loads((HOME / 'derive/runtime/receipt.template.json').read_text())
    tree = dest / 'simruntime'
    r.update(tree=str(tree), runtime_root=str(tree / 'Contents/Resources/RuntimeRoot'),
             manifest_sha256=sha(dest / 'manifest.jsonl'), manifest_entries=len(layout['entries']),
             # lab 4 L4-0120: no derive timestamp in the receipt. Its sha is the runtime receipt that keys the generation
             # resource view and the simulator shared cache, so a timestamp made every re-derive with unchanged inputs (a kit
             # file change, `setup --derive`) a new view and a 2.8 GB cache rebuild, and left every app's order record on
             # the old cache. MEASURED lab 4 turn 29: a launch.py-only change moved it 11fc191e -> 4ee10eae.
             derived={'by': 'frostline derive (canon4.10)', 'dropped': layout['dropped']})
    infra = HOME / 'infra'
    files = {}
    for rel in r['tool']['files_sha256']:
        name = rel.split('/', 1)[1]   # runtime/<x> -> the kit's vendored runtime-verdict10/<x>
        files['runtime-verdict10/' + name] = sha(infra / 'runtime-verdict10' / name)
    r['tool'] = {'commit': os.environ.get('FROSTLINE_PROVIDER_HEAD') or (HOME / 'frostline/PROVIDER-HEAD').read_text().strip(),
                 'files_sha256': files}
    (dest / 'receipt.json').write_text(json.dumps(r, indent=2, sort_keys=True) + '\n')
    return sha(dest / 'receipt.json')


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--xctest-platform', type=Path, help='your Xcode 26.6 (17F113): Xcode.app, or a copy of its '
                    'iPhoneSimulator.platform/Developer')
    ap.add_argument('--force', action='store_true')
    a = ap.parse_args()
    recipe = json.loads((HOME / 'stack/core.json').read_text())
    layer = CACHE / 'runtimes' / RUNTIME
    rec = json.loads((layer / 'receipt.json').read_text()) if (layer / 'receipt.json').is_file() else None
    if rec is None:
        raise SystemExit('derive: no runtime layer at %s (run `frostline setup` first)' % layer)
    inv = rec.get('inventory_sha256')
    if inv != recipe['runtime_base']['inventory_sha256'] or sha(layer / 'inventory.jsonl.xz') != rec.get('inventory_xz_sha256') \
            or rec.get('complete') is not True:
        raise SystemExit('derive: the runtime layer at %s is incomplete or not the kit pin %s (frostline setup --verify)'
                         % (layer, recipe['runtime_base']['inventory_sha256'][:12]))
    out = STATE / 'derived'
    out.mkdir(parents=True, exist_ok=True)
    root = layer / 'RuntimeRoot'
    xcode = None
    if a.xctest_platform:
        xcode = xctest_platform_files(a.xctest_platform, json.loads((HOME / 'derive/additions-xct/layout.json').read_text()))
    derived = {}
    t0 = time.monotonic()
    for name in ('font', 'coreglyphs', 'extra-fonts', 'icu', 'textinputui', 'additions', 'additions-glass', 'additions-car', 'additions-xct'):
        layout = json.loads((HOME / 'derive' / name / 'layout.json').read_text())
        dest = out / name
        if not a.force and dest.is_dir() and (dest / 'receipt.json').is_file() and sha(dest / 'receipt.json') == layout['receipt_sha256']:
            derived[name] = {'path': str(dest), 'receipt_sha256': layout['receipt_sha256']}
            continue
        if build_tree(name, layout, dest, root, xcode if name == 'additions-xct' else None):
            assert sha(dest / 'receipt.json') == layout['receipt_sha256'], name + ' receipt differs from the kit pin'
            derived[name] = {'path': str(dest), 'receipt_sha256': layout['receipt_sha256']}
        else:
            say(stage='derive', tree=name, skipped='needs --xctest-platform (only for frostline test)')
    layout = json.loads((HOME / 'derive/runtime/layout.json').read_text())
    dest = out / 'runtime'
    link_layer = layer_is_image(root) and os.environ.get('FROSTLINE_DERIVE_LAYER_LINKS', '1') != '0'   # canon4.26
    links_rec = dest / 'layer-links.json'
    if a.force or not (dest / 'receipt.json').is_file() or link_layer != links_rec.is_file():
        dest.mkdir(exist_ok=True)
        with contextlib.suppress(OSError):
            links_rec.unlink()
        linked = {}
        build_tree('runtime', {'entries': layout['entries']}, dest / 'simruntime', root, link_layer=link_layer, linked=linked)
        if linked:
            links_rec.write_text(json.dumps({'kind': 'frostline-derive-layer-links', 'layer': str(root), 'links': linked},
                                            indent=0, sort_keys=True) + '\n')
    linked = json.loads(links_rec.read_text())['links'] if links_rec.is_file() else {}
    derived['runtime'] = {'path': str(dest), 'receipt_sha256': runtime_receipt(dest, linked_layout(layout, linked))}
    if linked:
        derived['runtime']['layer_links'] = len(linked)
    # the pinned DNS-SD upstream source
    up = recipe['dns_upstream']
    arch = CACHE / 'upstream' / ('mDNSResponder-%s.tar.gz' % up['commit'])
    if not arch.is_file() or sha(arch) != up['archive_sha256']:
        arch.parent.mkdir(parents=True, exist_ok=True)
        tmp = arch.with_name(arch.name + '.part')
        with urllib.request.urlopen(up['archive_url'], timeout=60) as r, open(tmp, 'wb') as f:
            shutil.copyfileobj(r, f)
        if sha(tmp) != up['archive_sha256']:
            os.unlink(tmp)
            raise SystemExit('derive: mDNSResponder archive does not hash as pinned')
        os.replace(tmp, arch)
    m = {'kind': 'frostline-machine', 'kit_recipe_sha256': recipe['kit']['recipe_content_sha256'], 'kit_version': recipe['version'],
         'runtime_base': {'path': str(layer), 'receipt_sha256': sha(layer / 'receipt.json'), 'inventory_sha256': inv},
         # canon4.11 H13: the runtime generation this machine was derived for, by name (kit_verify and launch.py compare it)
         'generation': {'runtime_version': recipe['runtime_base'].get('runtime_version'), 'runtime_build': recipe['runtime_base'].get('runtime_build'),
                        'inventory_sha256': inv, 'kit_version': recipe['version']},
         'derived': derived, 'dns_upstream': str(arch), 'seconds': round(time.monotonic() - t0, 1)}
    tmp = STATE / '.machine.json.tmp'
    tmp.write_text(json.dumps(m, indent=1, sort_keys=True) + '\n')
    os.replace(tmp, STATE / 'machine.json')
    say(stage='derive', done=True, seconds=m['seconds'], trees=sorted(derived), machine=str(STATE / 'machine.json'))


if __name__ == '__main__':
    main()
