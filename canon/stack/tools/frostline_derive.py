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
import argparse, contextlib, errno, fcntl, hashlib, json, lzma, os, re, shlex, shutil, stat, sys, time, urllib.request
from pathlib import Path, PurePosixPath
from types import ModuleType

HOME = Path(os.environ.get('FROSTLINE_HOME') or Path(__file__).resolve().parents[2])
STATE = Path(os.environ.get('FROSTLINE_STATE') or os.path.expanduser('~/.local/state/frostline'))
CACHE = Path(os.environ.get('FROSTLINE_CACHE') or STATE / 'cache')
_RUNTIMES = []


def _runtimes() -> ModuleType:
    """frostline_runtimes.py beside this file (the default runtime, from the runtime descriptors); loaded once."""
    if not _RUNTIMES:
        import importlib.util as _ilu
        spec = _ilu.spec_from_file_location('frostline_runtimes', Path(__file__).resolve().with_name('frostline_runtimes.py'))
        if spec is None or spec.loader is None:
            raise SystemExit("frostline: cannot load the runtime catalog reader")
        m = _ilu.module_from_spec(spec)
        spec.loader.exec_module(m)
        _RUNTIMES.append(m)
    return _RUNTIMES[0]


RUNTIME = _runtimes().default_setup_key()   # the default runtime's setup key (canon/stack/runtimes); --key: an opt-in one's
LAYER = _runtimes().loader().layer_path(_runtimes().default_descriptor())   # its sealed runtime below CACHE/runtimes
SPEC, TRANSFER = 'derive', 'infra/runtime-transfer'   # the kit's launch-input spec for RUNTIME (--key: derive/runtimes/<key>)
XCT_PINNED = {'additions-xct': {'xctest': {'form': 'pinned', 'version': '26.6', 'build': '17F113'}}}   # the kit's own Xcode bytes


def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 22), b''):
            h.update(b)
    return h.hexdigest()


# The import-only kit (canon/stack/kit/kit_variant.py) ships the files that list runtime files with each runtime file's sha256
# replaced by `@L<n>@` (`@U<n>@`: written in upper case, as a certificate's file name), n its row in the runtime's inventory.
# They get their hashes back here from this machine's sealed layer, whose inventory setup checked against the fingerprint,
# and must then hash as derive/TOKENS.json records. In the download kit nothing is tokenised and TOKENS.json is absent.
TOKEN = re.compile(rb'@([LU])([0-9]+)@')
_HYDRATE: dict = {}


def kit_bytes(rel: str) -> bytes:
    """A kit file as derive uses it (hashes put back in a tokenised one)."""
    data = (HOME / rel).read_bytes()
    if 'tokens' not in _HYDRATE:
        p = HOME / SPEC / 'TOKENS.json'
        _HYDRATE['tokens'] = json.loads(p.read_text())['files'] if p.is_file() else {}
    rec = _HYDRATE['tokens'].get(rel)
    if rec is None:
        return data
    if 'hashes' not in _HYDRATE:
        inv = CACHE / 'runtimes' / LAYER / 'inventory.jsonl.xz'
        _HYDRATE['hashes'] = [json.loads(line).get('h') for line in lzma.decompress(inv.read_bytes()).splitlines()]
    hashes = _HYDRATE['hashes']

    def one(m):
        n = int(m.group(2))
        if n >= len(hashes) or not hashes[n]:
            raise SystemExit(f'derive: {rel} names row {n} of the runtime inventory, which is no file')
        return (hashes[n].upper() if m.group(1) == b'U' else hashes[n]).encode()

    data = TOKEN.sub(one, data)
    if hashlib.sha256(data).hexdigest() != rec['sha256']:
        raise SystemExit(f"derive: {rel} does not hash as the kit records once this runtime's hashes are in it")
    return data


def kit_json(rel: str):
    return json.loads(kit_bytes(rel))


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


# The composed runtime's Mach-O files are relative symlinks into the runtime layer (canon4.26 for image hosts; every host since
# 12-02), so an image's real path is Apple's complete bundle, resources beside it. The composed folders hold the images and
# Info.plist only, and a resource view cannot hard link a store file into itself (another mount, EXDEV, and not the account's
# file, EPERM): its link to a composed image has to end somewhere that has the resources. One inode per image for every view,
# which is what the dyld shared cache validates; and 2.76 GB less on disk (MEASURED: every one a layer file at the same path).
# What stays a real file stays a copy: every non-Mach-O file (plists and other files a reader opens with O_NOFOLLOW, e.g.
# FeatureFlags), usr/lib (dyld_sim, libdyld, libSystem: the loader and the resource view's pinned image copies), the images the
# resource view copies or authenticates as regular files (SFSymbols, CoreUI, UIKitCore), the frameworks DisplayHost maps by
# their composed path (PROVIDER_PINNED_FRAMEWORKS in app-runner/run.py), UIKit (ui-frame-probe hashes it) and P192's
# sibling-resource images.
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


def layer_linkable(rel, src):
    """canon4.26: a composed-runtime file (rel below RuntimeRoot) that is a link into the layer"""
    if rel in LINK_KEEP or rel.startswith('usr/lib/'):
        return False
    try:
        with open(src, 'rb') as f:
            return f.read(4) in MACHO_MAGIC
    except OSError:
        return False


def inside(rel: str, links: set[tuple[str, ...]]) -> tuple[str, ...]:
    """REL, a row's place in its tree. Refused when a file written there would lie elsewhere: an absolute path, a `..`, or a way
    through one of LINKS, the links that the rows before it made"""
    parts = PurePosixPath(rel).parts
    if not parts or rel.startswith('/') or '..' in parts or any(parts[:n] in links for n in range(1, len(parts) + 1)):
        raise SystemExit(f'derive: {json.dumps(rel)} names a place outside its tree')
    return parts


def build_tree(name, layout, dest, layer_root, xcode=None, link_layer=False, linked=None):
    tmp = dest.with_name('.%s.%d' % (dest.name, os.getpid()))
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    dirs, links = [], set()
    n = 0
    for e in layout['entries']:
        rel = e.get('p') or e['path']
        place = inside(rel, links)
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
            links.add(place)
            os.utime(p, ns=(mtime, mtime), follow_symlinks=False)
            continue
        digest = e.get('h') or e['sha256']
        src = e['src']
        if src.startswith('layer:') and link_layer and layer_linkable(src[6:], layer_root / src[6:]):   # canon4.26
            source = layer_root / src[6:]
            if not stat.S_ISREG(source.lstat().st_mode) or sha(source) != digest:   # the pin a copy was checked against
                raise SystemExit(f'derive: {source} does not hash as pinned ({digest})')
            target = os.path.relpath(os.path.realpath(source), os.path.realpath(p.parent))   # the state may be behind a link
            os.symlink(target, p)
            links.add(place)
            if not os.path.samefile(p, source):
                raise SystemExit(f'derive: the link {rel} -> {target} does not reach {source}')
            os.utime(p, ns=(mtime, mtime), follow_symlinks=False)
            if linked is not None:
                linked[rel] = target
            n += 1
            continue
        if src.startswith('layer:'):
            copy_checked(layer_root / src[6:], p, digest)
        elif src == 'kit':
            kit_rel = f'{SPEC}/{name}/files/{rel}'
            if kit_rel in _HYDRATE.get('tokens', {}):   # a receipt that lists runtime files: its hashes put back
                data = kit_bytes(kit_rel)
                if hashlib.sha256(data).hexdigest() != digest:
                    raise SystemExit(f'derive: {kit_rel} does not hash as pinned ({digest})')
                with open(p, 'xb') as o:
                    o.write(data)
            else:
                copy_checked(HOME / kit_rel, p, digest)
        elif src.startswith('kit:'):   # a list own_lists() made: a file of ours at its place in the default runtime's folder
            copy_checked(HOME / src[4:], p, digest)
        elif src == 'made':
            assert hashlib.sha256(e['text'].encode()).hexdigest() == digest, 'derive: a made receipt differs from its digest'
            p.write_text(e['text'])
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
    old = dest.with_name('.%s.old.%d' % (dest.name, os.getpid())) if dest.exists() else None
    if old:
        os.rename(dest, old)
    os.rename(tmp, dest)   # at once: a stop while the old tree is deleted must not leave the place empty
    if old:
        for q in [old, *old.rglob('*')]:
            if q.is_dir() and not q.is_symlink():
                os.chmod(q, 0o700)
        shutil.rmtree(old)
    say(stage='derive', tree=name, files=n, entries=len(layout['entries']))
    return True


# lab 3 v58 (L3-0316): Xcode versions whose XCTest files a kit pins byte for byte (derive/additions-xct/layout.json). Any other
# Xcode from 26.6 on is derived on this machine ("derived" form): the kit's additions-xct rows without the pinned Xcode rows, plus
# the user's platform runtime files (XCT_RUNTIME_FILES), with a receipt made here and recorded in machine.json. Xcode 26.6 is
# unobtainable now (Macs update in place); every new user has Xcode 27.x.
XCT_MIN = (26, 6)


def xct_runtime_file(rel):
    """a platform-relative file (under Developer/) that a test process loads or runs; build-only inputs (headers, docs,
    x86_64 interfaces, Xcode's own tool frameworks) are left out"""
    parts = rel.split('/')
    if rel.endswith('.swiftdoc') or '/Headers/' in rel or 'x86_64-apple-ios-simulator' in rel or rel.endswith('.a'):
        return False
    if rel.startswith('Library/Frameworks/') and len(parts) > 3 and parts[2].endswith('.framework'):
        return True
    if rel.startswith('Library/PrivateFrameworks/') and len(parts) > 3 and parts[2].startswith('XC') and parts[2].endswith('.framework'):
        return True
    if rel.startswith('Library/Xcode/Agents/'):
        return True
    return rel.startswith('usr/lib/') and (rel.endswith('.dylib') or rel.endswith('.swiftinterface'))


def xctest_version(root):
    """(XCTest.framework's CFBundleShortVersionString, DTXcodeBuild, (major, minor) of the Xcode that shipped it) or (None, None, ()).
    The Xcode release is DTXcode ("2660" is 26.6): the framework's own version is "16.0" in every Xcode 26."""
    import plistlib
    try:
        d = plistlib.load(open(Path(root) / 'Library/Frameworks/XCTest.framework/Info.plist', 'rb'))
        xcode = divmod(int(d.get('DTXcode') or 0) // 10, 10)
        return str(d.get('CFBundleShortVersionString') or ''), str(d.get('DTXcodeBuild') or ''), xcode
    except (OSError, ValueError):
        return None, None, ()


def derived_xct_layout(layout, plat_root, version, build, own: Path | None = None):
    """lab 3 v58: the additions-xct layout for an Xcode this kit does not pin: (layout, {sha: path}, receipt text). The receipt is the
    kit's additions-xct receipt with its Developer/ rows replaced by the user's files (same format; additions.py verifies it).
    OWN: the RuntimeRoot of a runtime with its own lists; LAYOUT is then its additions, made here, whose files name their sources
    themselves. Such a runtime is laid under a launch whole, with the two test frameworks it brings for its own test daemon
    (XCTestSupport, XCTAutomationSupport, of an older Xcode): Xcode's stand in for them, as on the default runtime, and a row says
    which file it "replaces", so that no other one can be covered."""
    if own:
        kit_receipt = json.loads(next(e for e in layout['entries'] if e['p'] == 'receipt.json')['text'])
        rows = list(kit_receipt['resources'])
        entries = [dict(e) for e in layout['entries'] if e['p'] != 'receipt.json']
    else:
        kit_receipt = kit_json(f'{SPEC}/additions-xct/files/receipt.json')
        # C144: use the same CoreUI color repositories as an ordinary application launch.
        # XCTest hosts and their target jobs share this runtime resource view.
        car_receipt = kit_json(f'{SPEC}/additions-car/files/receipt.json')
        car_layout = kit_json(f'{SPEC}/additions-car/layout.json')
        rows = [r for r in car_receipt['resources'] if not r['relative'].startswith('Developer/')]
        entries = [dict(e) for e in car_layout['entries'] if (e.get('p') or e['path']) != 'receipt.json'
                   and not (e.get('p') or e['path']).startswith('resources/Developer')]
        # build_tree resolves src=kit against additions-xct; car bytes are already
        # receipt-verified by the preceding additions-car derivation in this loop.
        for e in entries:
            if (e.get('k') or e.get('type')) in ('f', 'file'):
                e['src'] = 'xcode'
    files, srcs = [], {}
    for e in entries:
        if e.get('src') == 'xcode':
            srcs[e.get('h') or e['sha256']] = STATE / 'derived/additions-car' / (e.get('p') or e['path'])
    for p in sorted(Path(plat_root).rglob('*')):
        rel = str(p.relative_to(plat_root))
        if p.is_symlink() or not p.is_file() or not xct_runtime_file(rel) or p.name.startswith('._'):
            continue
        digest, st = sha(p), p.stat()
        execu = bool(st.st_mode & 0o111)
        srcs[digest] = p
        mode = 0o555 if execu else 0o444
        entries.append({'p': 'resources/Developer/' + rel, 'k': 'f', 'm': mode, 't_ns': st.st_mtime_ns, 'h': digest, 's': st.st_size,
                        'src': 'xcode'})
        row = {'relative': 'Developer/' + rel, 'size': st.st_size, 'sha256': digest,
               'origin': 'Xcode %s (%s) iPhoneSimulator.platform/Developer/%s: the user\'s own copy, derived on this machine '
                         '(frostline setup --derive --xctest-platform)' % (version, build, rel)}
        if execu:
            row['mode'] = 0o555
        theirs = own / 'Developer' / rel if own else None
        if theirs and theirs.is_file() and (was := sha(theirs)) != digest:
            row['replaces'] = was
        rows.append(row)
        files.append(rel)
    need = ('Library/Frameworks/XCTest.framework/XCTest', 'Library/PrivateFrameworks/XCTestCore.framework/XCTestCore',
            'Library/Xcode/Agents/xctest', 'usr/lib/libXCTestBundleInject.dylib')
    missing = [n for n in need if n not in files]
    if missing:
        raise SystemExit('derive: --xctest-platform %s (Xcode %s %s) lacks %s; pass a complete copy of '
                         'Xcode.app/Contents/Developer/Platforms/iPhoneSimulator.platform/Developer' % (plat_root, version, build, ', '.join(missing)))
    rec = dict(kit_receipt, resources=rows,
               resources_reason=kit_receipt.get('resources_reason', '') + ' lab 3 v58: the Developer/ files are this machine\'s Xcode %s (%s) '
               'XCTest and Swift Testing runtime files (derived form, receipt made here).' % (version, build))
    text = json.dumps(rec, indent=2, sort_keys=True) + '\n'
    tmpdir = STATE / 'tmp'
    tmpdir.mkdir(parents=True, exist_ok=True)
    rp = tmpdir / ('additions-xct-receipt.%d.json' % os.getpid())
    rp.write_text(text)
    rd = sha(rp)
    srcs[rd] = rp
    kit_entry = next(e for e in layout['entries'] if (e.get('p') or e['path']) == 'receipt.json')
    entries.insert(0, dict(kit_entry, h=rd, s=len(text.encode()), src='xcode'))
    return dict(layout, entries=entries, receipt_sha256=rd), srcs, rp


def derive_xct(layout: dict, dest: Path, platform: Path | str, version: str | None, build: str | None, layer_root: Path, have: dict | None = None,
               own: bool = False) -> dict:
    """the tree DEST for test runs: this kit's own files and the XCTest files under PLATFORM, from Xcode VERSION (BUILD), put in place whole.
    -> its row for machine.json; HAVE, the row of the tree that is there, when that is the same already. OWN: LAYOUT is of a runtime with
    its own lists"""
    dlayout, srcs, rp = derived_xct_layout(layout, platform, version, build, layer_root if own else None)
    try:
        if have and dlayout['receipt_sha256'] == have.get('receipt_sha256') == sha(dest / 'receipt.json'):
            return have
        build_tree('additions-xct', dlayout, dest, layer_root, srcs)   # beside DEST first, so its files may come from there
    finally:
        with contextlib.suppress(OSError):
            rp.unlink()
    receipt = sha(dest / 'receipt.json')
    assert receipt == dlayout['receipt_sha256'], 'additions-xct receipt differs from the one derived'
    return {'path': str(dest), 'receipt_sha256': receipt,
            'xctest': {'form': 'derived', 'version': version, 'build': build,
                       'files': sum(1 for e in dlayout['entries'] if (e.get('p') or '').startswith('resources/Developer/'))}}


def xct_files_whole(tree: Path) -> bool:
    """whether TREE has XCTest files and each has the sum that the tree's receipt names"""
    files = [r for r in json.loads((tree / 'receipt.json').read_text())['resources'] if r['relative'].startswith('Developer/')]
    return bool(files) and all(sha(tree / 'resources' / r['relative']) == r['sha256'] for r in files)


def xctest_given(row: dict) -> bool:
    """whether the XCTest files that machine.json names for the default runtime (ROW: its derived additions-xct) are there, each as its receipt says"""
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        return sha(Path(row['path']) / 'receipt.json') == row['receipt_sha256'] and xct_files_whole(Path(row['path']))
    return False


def renewed_xct(layout: dict, dest: Path, was: dict, layer_root: Path) -> dict | None:
    """an update has no Xcode at hand: the XCTest files stay as the tree DEST has them (WAS: its row in machine.json), each with the sum its
    receipt names, and this kit's own files take the place of the older kit's. The whole tree used to stay, so a UI test went on with the
    drawing libraries of the kit that first saw the Xcode, while `up` had the new ones. -> the row, or None when the tree is not that one"""
    row, whole = None, False
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        row = was if sha(dest / 'receipt.json') == was.get('receipt_sha256') else None
        whole = xct_files_whole(dest)
    if whole:   # also behind an update that ended between the tree and its row
        try:
            return derive_xct(layout, dest, dest / 'resources/Developer', was['xctest'].get('version'), was['xctest'].get('build'), layer_root, row)
        except (SystemExit, OSError) as e:
            say(stage='derive', tree='additions-xct', kept=f'as an earlier kit made it: {str(e)[:300]}')
    return row


# lab 4 L4-0189 (dogfood 4.34 #4): what --xctest-platform may name, and where the platform's Developer folder is inside each
PLATFORM_FORMS = (('Contents/Developer/Platforms/iPhoneSimulator.platform/Developer', 'Xcode.app'),
                  ('Developer/Platforms/iPhoneSimulator.platform/Developer', 'Xcode.app/Contents'),
                  ('Platforms/iPhoneSimulator.platform/Developer', 'Xcode.app/Contents/Developer'),
                  ('Developer', 'iPhoneSimulator.platform'),
                  ('', 'iPhoneSimulator.platform/Developer'))


def platform_developer(root, arg=None):
    """the iPhoneSimulator.platform/Developer directory inside ROOT (Xcode.app, Contents, Contents/Developer, the platform, or
    the platform's Developer itself), or SystemExit naming every place that was looked at"""
    for rel, _form in PLATFORM_FORMS:
        cand = root / rel if rel else root
        if (cand / 'Library/Frameworks').is_dir():
            return cand
    looked = '; '.join('%s (%s)' % ((root / rel / 'Library/Frameworks') if rel else (root / 'Library/Frameworks'), form)
                       for rel, form in PLATFORM_FORMS)
    # the needle setup's hint table matches ('holds no iPhoneSimulator platform') stays at the end: setup keeps the last 600 chars
    raise SystemExit('derive: --xctest-platform %s: looked for Library/Frameworks at %s. It holds no iPhoneSimulator platform: '
                     'pass Xcode.app (26.6 or later) as copied from a Mac, with Contents/Developer/Platforms/iPhoneSimulator.platform '
                     'inside it' % (arg or root, looked))


def xctest_platform_files(arg, layout):
    """lab 3 0231: {sha256: path} of the user's XCTest files. ARG may be Xcode.app, its Contents/Developer, the
    iPhoneSimulator.platform or that platform's Developer directory. Only files whose size matches a pinned entry are hashed
    (the platform also holds the multi-GB simulator SDK)."""
    root = Path(arg).expanduser().resolve()
    if not os.access(root, os.R_OK | os.X_OK):   # canon4.17: setup runs as the service user (installed kit)
        import getpass
        raise SystemExit('derive: --xctest-platform %s is not readable by the %s user that runs Frostline; copy it where that '
                         'user can read it (for example cp -r %s /var/tmp/) and pass that path' % (arg, getpass.getuser(), shlex.quote(str(arg))))
    if not root.is_dir():
        raise SystemExit('derive: --xctest-platform %s is not a directory' % arg)
    root = platform_developer(root, arg)
    sizes = {e['s'] for e in layout['entries'] if e.get('src') == 'xcode' and 's' in e}
    found = {}
    for p in root.rglob('*'):
        if p.is_file() and not p.is_symlink() and (not sizes or p.stat().st_size in sizes):
            found.setdefault(sha(p), p)
    found['_root'] = str(root)
    return found


def linked_layout(layout, linked):
    """canon4.26: the composed-runtime layout as derived: each linked file is a symlink entry (the tree verifier then checks
    its link text and mtime; the bytes are the sealed layer's)"""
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


def derive_runtime(layout: dict, dest: Path, layer_root: Path, force: bool = False) -> dict:
    """The composed runtime at dest/simruntime, its images linked into the layer; -> {entry path: link text}. Made again when
    forced, never receipted, or not recorded as links into this layer (a tree of copies from an older kit has no record)."""
    links_rec = dest / 'layer-links.json'
    made = {}
    with contextlib.suppress(OSError, ValueError):
        made = json.loads(links_rec.read_text())
    tree, root = dest / 'simruntime', layout['trailer']['root']   # its mode, never setup's umask 022 (#2838; dogfood 12-14)
    if not force and (dest / 'receipt.json').is_file() and made.get('layer') == str(layer_root) and 'links' in made:
        try:
            fd = os.open(tree, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)   # a link put there is never followed
        except OSError as e:   # a link or a file where the tree was goes, never followed; the tree is built again below
            if e.errno in (errno.ELOOP, errno.ENOTDIR):
                os.unlink(tree)
        else:
            try:
                os.fchmod(fd, stat.S_IMODE(root['mode']))   # a root made before this fix
            finally:
                os.close(fd)
            return made['links']
    dest.mkdir(exist_ok=True)
    with contextlib.suppress(OSError):
        links_rec.unlink()
    linked: dict = {}
    build_tree('runtime', {'entries': layout['entries'], 'root_mode': stat.S_IMODE(root['mode']), 'root_t_ns': root['mtime_ns']},
               tree, layer_root, link_layer=True, linked=linked)
    links_rec.write_text(json.dumps({'kind': 'frostline-derive-layer-links', 'layer': str(layer_root), 'links': linked},
                                    indent=0, sort_keys=True) + '\n')
    return linked


def runtime_receipt(dest, layout):
    """This machine's composed-runtime receipt: the lab template with this tree, the kit's verifier sources and the
    reduced manifest (the two simruntime bundle plists are not part of the runtime layer)."""
    lines = [json.dumps(layout['header'], sort_keys=True)]
    for e in layout['entries']:
        lines.append(json.dumps({k: v for k, v in e.items() if k != 'src'}, sort_keys=True))
    lines.append(json.dumps(layout['trailer'], sort_keys=True))
    (dest / 'manifest.jsonl').write_text('\n'.join(lines) + '\n')
    r = kit_json(f'{SPEC}/runtime/receipt.template.json')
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


def runtime_transfer(dest: Path) -> dict:
    """The runtime closure's receipt and manifest the launch reads (FROSTLINE_RUNTIME_TRANSFER): the manifest uncompressed and
    checked by the receipt's own sha256 of it (the import-only kit ships it tokenised, not as xz)."""
    receipt = kit_bytes(f'{TRANSFER}/receipt.json')
    xz = HOME / TRANSFER / 'manifest.jsonl.xz'
    raw = lzma.decompress(xz.read_bytes()) if xz.is_file() else kit_bytes(f'{TRANSFER}/manifest.jsonl')
    if hashlib.sha256(raw).hexdigest() != json.loads(receipt)['manifest']['sha256']:
        raise SystemExit('derive: the runtime transfer manifest does not hash as its receipt pins')
    tmp = dest.with_name(f'.{dest.name}.{os.getpid()}')
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    (tmp / 'receipt.json').write_bytes(receipt)
    (tmp / 'manifest.jsonl').write_bytes(raw)
    if dest.exists():
        shutil.rmtree(dest)
    os.rename(tmp, dest)
    return {'path': str(dest), 'receipt_sha256': hashlib.sha256(receipt).hexdigest()}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--xctest-platform', type=Path, help='your Xcode (26.6 or later, e.g. 27.2): Xcode.app, its Contents/Developer, '
                    'its iPhoneSimulator.platform, or that platform\'s Developer folder')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--key', help="an opt-in runtime's setup key: its launch inputs go beside the default's (machine.json runtimes)")
    a = ap.parse_args()
    global RUNTIME, LAYER, SPEC, TRANSFER
    recipe = json.loads((HOME / 'stack/core.json').read_text())
    pin, other = recipe['runtime_base']['inventory_sha256'], a.key is not None
    own: dict = {}   # the lists of a runtime that brings every file of Apple's itself (frostline_runtimes.own_lists)
    if other:   # one rule for every table: this runtime's own descriptor, spec and layer, never the default's
        rd = _runtimes().loader()
        try:   # '' or any name of the default runtime is not an opt-in key
            desc = rd.load_descriptor(a.key or RUNTIME)   # '' is the default's name too
        except rd.DescriptorError as e:
            raise SystemExit(f'derive: --key {a.key}: {e}') from None
        if desc.get('default'):
            raise SystemExit("derive: --key names an opt-in runtime; the kit's default runtime derives with no --key")
        RUNTIME, pin = desc['runtime']['cache_key'], desc['pins']['base_layer']['inventory_sha256']
        LAYER = rd.layer_path(desc)
        SPEC, TRANSFER = f'derive/runtimes/{RUNTIME}', f'derive/runtimes/{RUNTIME}/runtime-transfer'
        own = {} if desc['status'] == 'partial' else _runtimes().own_lists(desc, HOME)
        if desc['status'] == 'partial' or not own and not (HOME / SPEC).is_dir():
            raise SystemExit(f"derive: this kit has no launch inputs for {desc['label']} ({desc['status']} runtime)")
    layer = CACHE / 'runtimes' / LAYER
    rec = json.loads((layer / 'receipt.json').read_text()) if (layer / 'receipt.json').is_file() else None
    if rec is None:
        raise SystemExit('derive: no runtime layer at %s (run `frostline setup` first)' % layer)
    inv = rec.get('inventory_sha256')
    if inv != pin or sha(layer / 'inventory.jsonl.xz') != rec.get('inventory_xz_sha256') or rec.get('complete') is not True:
        raise SystemExit('derive: the runtime layer at %s is incomplete or not the kit pin %s (frostline setup --verify)' % (layer, pin[:12]))
    out = STATE / 'derived' / ('runtimes/' + RUNTIME if other else '')
    if not os.access(next(p for p in (out, *out.parents) if p.exists()), os.W_OK):   # an installed account: the store is root's
        raise SystemExit('derive: this install keeps its launch inputs in the shared store, which only root writes: ' + shlex.join(
            ['sudo', 'bash', f'{HOME}/install/install.sh',
             *(['--runtime', RUNTIME] if other else ['--yes', *(['--xctest-platform', str(a.xctest_platform.resolve())] if a.xctest_platform else [])])]))
    out.mkdir(parents=True, exist_ok=True)
    root = layer / 'RuntimeRoot'
    xcode = None
    xct_form = None   # lab 3 v58: 'pinned' (the kit's Xcode bytes) or 'derived' (another Xcode from 26.6 on, receipt made here)
    lock = (STATE / 'derived/.derive.lock').open('a')   # one derive at a time, so no machine.json update is lost
    fcntl.flock(lock, fcntl.LOCK_EX)
    old_machine = {}
    with contextlib.suppress(OSError, ValueError):
        old_machine = json.loads((STATE / 'machine.json').read_text())
    if other and old_machine.get('kit_recipe_sha256') != recipe['kit']['recipe_content_sha256']:   # FU-1: by this kit
        raise SystemExit('derive: derive the default runtime first (frostline setup --derive)')
    prior, pinned = (old_machine.get('runtimes') or {}).get(RUNTIME, {}) if other else old_machine, {} if other else XCT_PINNED
    if a.xctest_platform and own:
        raise SystemExit(f"derive: {desc['label']} takes the XCTest files that the default runtime has: give --xctest-platform to the default "
                         'one (without --key), then derive this one again without it')
    beside = {}
    if own:   # XCTest is Xcode's, the same files on every iOS: those the default runtime was given, checked against its receipt
        given = (old_machine.get('derived') or {}).get('additions-xct') or {}
        whole = xctest_given(given)
        beside = {'xctest_from': given['receipt_sha256'] if whole else None}   # frostline_setup.derive_stale: another Xcode given since
        if whole:
            xcode, xct_form = {'_root': Path(given['path']) / 'resources/Developer'}, 'derived'
            version, build = (given.get('xctest') or {}).get('version'), (given.get('xctest') or {}).get('build')
        elif given:
            say(stage='derive', tree='additions-xct', skipped='the XCTest files of the default runtime are damaged',
                damaged=f"{desc['label']} goes on without UI tests and unit tests: the XCTest files that iOS {recipe['runtime_base'].get('runtime_version')} was given are damaged. "
                        'Give your Xcode again: sudo bash /opt/frostline/install/install.sh --yes --xctest-platform DIR')
    if a.xctest_platform:
        xlayout = kit_json(f'{SPEC}/additions-xct/layout.json')
        xcode = xctest_platform_files(a.xctest_platform, xlayout)
        version, build, release = xctest_version(xcode['_root'])
        # the import-only kit pins no Xcode bytes (its xcode rows carry no hash): every Xcode is derived here
        pinned_hashes = {(e.get('h') or e.get('sha256')) for e in xlayout['entries'] if e.get('src') == 'xcode'} - {None}
        # C143: a complete platform includes the UI runner. Its receipt must include
        # that app even when the older kit's pinned XCTest layout predates UI tests.
        has_runner = (Path(xcode['_root']) / 'Library/Xcode/Agents/XCTRunner.app/Info.plist').is_file()
        if pinned_hashes and pinned_hashes <= set(xcode):
            xct_form = 'derived' if has_runner else 'pinned'
        elif release >= XCT_MIN and os.environ.get('FROSTLINE_XCT_DERIVED', '1') != '0':
            xct_form = 'derived'
        else:
            raise SystemExit('derive: --xctest-platform %s holds XCTest %s (%s); this kit takes Xcode 26.6 and later '
                             '(Xcode.app/Contents/Developer/Platforms/iPhoneSimulator.platform/Developer)' % (xcode['_root'], version or '?', build or '?'))
        say(stage='derive', xctest_platform=xcode['_root'], xctest_version=version, xctest_build=build, form=xct_form)
    derived = {}
    t0 = time.monotonic()
    for name in ('font', 'coreglyphs', 'extra-fonts', 'icu', 'textinputui', 'additions', 'additions-glass', 'additions-car', 'additions-xct'):
        own_xct = bool(own) and name == 'additions-xct' and xct_form is not None
        if name not in own and not own_xct if own else other and not (HOME / SPEC / name / 'layout.json').is_file():
            continue   # an opt-in runtime's spec names the trees it has
        layout = own[_runtimes().OWN_LIST_TREE] if own_xct else own.get(name) or kit_json(f'{SPEC}/{name}/layout.json')
        dest = out / name
        if name == 'additions-xct' and xct_form is None:   # lab 3 v58: the person gave their Xcode to an earlier derive
            od = (prior.get('derived') or {}).get(name) or {}   # FU-5: this runtime's own earlier tree
            if od.get('xctest', {}).get('form') == 'derived' and (row := renewed_xct(layout, dest, od, root)):
                derived[name] = row
                continue
        if name == 'additions-xct' and xct_form == 'derived':
            had = (prior.get('derived') or {}).get(name) if own_xct and not a.force and (dest / 'receipt.json').is_file() else None
            derived[name] = derive_xct(layout, dest, xcode['_root'], version, build, root, had, own=own_xct)
            continue
        if not a.force and dest.is_dir() and (dest / 'receipt.json').is_file() and sha(dest / 'receipt.json') == layout['receipt_sha256']:
            derived[name] = dict(path=str(dest), receipt_sha256=layout['receipt_sha256'], **pinned.get(name, {}))
            continue
        if name == 'additions-xct' and xcode is None:   # made from a user's Xcode: without one there is nothing to build (the folder may be read-only)
            say(stage='derive', tree=name, skipped='needs --xctest-platform (only for frostline test)')
            continue
        if build_tree(name, layout, dest, root, xcode if name == 'additions-xct' else None):
            assert sha(dest / 'receipt.json') == layout['receipt_sha256'], name + ' receipt differs from the kit pin'
            derived[name] = dict(path=str(dest), receipt_sha256=layout['receipt_sha256'], **pinned.get(name, {}))
        else:
            say(stage='derive', tree=name, skipped='needs --xctest-platform (only for frostline test)')
    if not own:   # with its own lists the sealed layer is the whole runtime: nothing is composed, and nothing was transferred
        layout = kit_json(f'{SPEC}/runtime/layout.json')
        dest = out / 'runtime'
        linked = derive_runtime(layout, dest, root, a.force)
        derived['runtime'] = {'path': str(dest), 'receipt_sha256': runtime_receipt(dest, linked_layout(layout, linked)),
                              'layer_links': len(linked)}
        derived['runtime-transfer'] = runtime_transfer(out / 'runtime-transfer')
    # the pinned DNS-SD upstream source
    up = recipe['dns_upstream']
    if not re.fullmatch('[0-9a-f]{40}', up['commit']):   # it is part of a file name
        raise SystemExit(f'derive: the DNS-SD source names no commit: {json.dumps(up["commit"])}')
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
         'generation': {'runtime_version': desc['runtime']['version'] if other else recipe['runtime_base'].get('runtime_version'),
                        'runtime_build': desc['runtime']['build'] if other else recipe['runtime_base'].get('runtime_build'),
                        'inventory_sha256': inv, 'kit_version': recipe['version']},
         'derived': derived, 'dns_upstream': str(arch), 'seconds': round(time.monotonic() - t0, 1), **beside}
    # the top level stays the default's; an opt-in runtime's inputs are runtimes[key], kept while they are this kit's
    kept = {k: v for k, v in (old_machine.get('runtimes') or {}).items() if v.get('kit_recipe_sha256') == m['kit_recipe_sha256']}
    m = dict(old_machine, runtimes=dict(kept, **{RUNTIME: m})) if other else dict(m, runtimes=kept) if kept else m
    tmp = STATE / f'.machine.json.{os.getpid()}.tmp'
    tmp.write_text(json.dumps(m, indent=1, sort_keys=True) + '\n')
    os.replace(tmp, STATE / 'machine.json')
    say(stage='derive', done=True, seconds=m['seconds'], trees=sorted(derived), machine=str(STATE / 'machine.json'))


if __name__ == '__main__':
    main()
