#!/usr/bin/env python3
"""The places of Apple's methods that DisplayHost checks, for iOS builds whose frameworks exist only in Apple's library cache.

DisplayHost calls into frameworks it has no headers for, so it first makes sure that each method is the one it knows: the source
names the method and its offset in the framework of the default runtime, and the framework is known by its file's sha256. A later
build whose frameworks are in no file (iOS 27.2) has neither that file nor those offsets. For such a build ``cached/BUILD.json``
holds the UUID of its cache and, for each framework, its UUID, the sha256 of the default runtime's file (what the source names it by) and one row per method:
name, offset in the default runtime (what the source says), offset in this build, and for the methods whose first bytes DisplayHost
compares, the sha256 of the first 32 bytes here. Two builds may hold one and the same framework (one UUID, the same offsets) whose
first bytes still differ: code names pages, and a page's distance is another in each cache. The cache's UUID says which bytes are meant.

Nothing is guessed. ``scan`` finds each method by its name, in the default runtime's file (where it must give the source's own
number) and in the cache, whose symbols name every method. ``emit-c`` writes the rows into runtime/arm-genuine-ca/cached_images.h;
a method without a row, or an image without one, is refused by DisplayHost. What a method does is not compared: README.md says who does.

    cached_images.py wanted                                     what the sources check (file, class, selector, offset)
    cached_images.py scan BUILD --default-root R --cache DIR    make cached/BUILD.json (on a machine that has both runtimes)
    cached_images.py emit-c --check | --write                   the generated part of cached_images.h
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
ROWS = HERE / 'cached'
HEADER = 'runtime/arm-genuine-ca/cached_images.h'
BEGIN = '/* BEGIN GENERATED cached images (canon/stack/runtimes/cached_images.py emit-c): do not edit, rescan. */'
END = '/* END GENERATED cached images */'
PRIVATE = '/System/Library/PrivateFrameworks/%s.framework/%s'
IMAGES = [PRIVATE % (n, n) for n in ('BaseBoard', 'BoardServices', 'BackBoardServices', 'FrontBoardServices', 'UIKitServices', 'UIKitCore')]
QUARTZCORE = '/System/Library/Frameworks/QuartzCore.framework/QuartzCore'
IMAGES.append(QUARTZCORE)
CODE_BYTES = 32   # what dh_code_same compares
# the sources whose checks ask the table. Each names a method and its offset in the default runtime in one of these forms
SCENE = 'arm-frontboard-provider/host_scene.m'
CLIENT = 'arm-frontboard-provider/cv_client_settings_consumer.m'
LISTENER = 'arm-uis-initialization/listener.m'
BRIDGE = 'arm-frontboard-provider/provider_bridge.m'
OUTPUT = 'arm-genuine-ca/genuine_ca_output.m'
LOADS = {   # source -> the class and method that its load() checks in the third framework, after BSAuditToken and BSServiceConnection
    'arm-hid-delivery/hid_delivery.m': '-[BKSHIDEventDeliveryManager _initWithConnectionFactory:forTesting:]',
    'arm-hid-delivery/hid_observer.m': '-[BKSHIDEventObserver _initWithConnectionFactory:]',
    'arm-keyboard-service/keyboard_service.m': '+[BKSHIDKeyboardService sharedInstance]',
}
HEX = r'(0x[0-9a-f]+)'


class RowError(ValueError):
    pass


def method(cls: str, selector: str, is_class: str | bool = False) -> str:
    return '%s[%s %s]' % ('+' if is_class in (True, 'YES') else '-', cls, selector)


def wanted(repo: Path = REPO) -> dict[str, dict[int, tuple[str, bool]]]:
    """{source: {offset in the default runtime: (method, its first bytes are compared)}} as the sources say it."""
    out: dict[str, dict[int, tuple[str, bool]]] = {}

    def add(source: str, name: str, offset: str, code: bool = False) -> None:
        rows, at = out.setdefault(source, {}), int(offset, 16)
        if rows.setdefault(at, (name, code))[0] != name:
            raise RowError('%s: %s and %s are both at 0x%x' % (source, rows[at][0], name, at))

    def text(source: str) -> str:
        return (repo / 'runtime' / source).read_text(encoding='utf-8')

    s = text(SCENE)
    for cls, sel, k, off in re.findall(r'methodOrigin\("(\w+)",@selector\(([\w:]+)\),(YES|NO),%s\)' % HEX, s):
        add(SCENE, method(cls, sel, k), off)
    core, client = 'FBSSceneSettingsCore', 'FBSSceneClientSettingsCore'
    for obj, sel, off in re.findall(r'ownedFBSDispatch\((\w+),@selector\(([\w:]+)\),"[^"]*",%s' % HEX, s):
        add(SCENE, method(client if obj == 'client' else core, sel), off)
    m = re.search(r'CVOwnedOrientationSetterOffset=%s;' % HEX, s)
    token = re.search(r'SEL factory=@selector\(([\w:]+)\)', s) or re.search(r'factory=NSSelectorFromString\(@"([\w:]+)"\)', s)
    made = re.search(r'methodOrigin\("FBSSceneIdentityToken",factory,YES,%s\)' % HEX, s)
    after = re.search(r'object_getClass\(_queue\)\),@selector\(([\w:]+)\),NO,%s\)' % HEX, s)
    if not (m and token and made and after):
        raise RowError('%s: a check has a form this scan does not know' % SCENE)
    add(SCENE, method(core, 'setInterfaceOrientation:'), m[1], True)
    add(SCENE, method('FBSSceneIdentityToken', token[1], True), made[1])
    add(SCENE, method('BSServiceDispatchQueue', after[1]), after[2])
    for sel, off in re.findall(r'layerGetter\(layer,@selector\(([\w:]+)\),"[^"]*",%s\)' % HEX, s):
        add(SCENE, method('FBSSceneLayer', sel), off)
    for cls, sel, off in re.findall(r'\{"(\w+)","([\w:]+)","[^"]*","\w+",%s\}' % HEX, s):
        add(SCENE, method(cls, sel), off)
    for cls, sel, k, off in re.findall(r'cvMethodOrigin\("(\w+)", @selector\(([\w:]+)\), (YES|NO), %s\)' % HEX, text(CLIENT)):
        add(CLIENT, method(cls, sel, k), off)
    for source, third in LOADS.items():
        s = text(source)
        offsets = re.search(r'uintptr_t offsets\[\]=\{%s,%s,%s\};' % (HEX, HEX, HEX), s)
        if not offsets:
            raise RowError('%s: load() has a form this scan does not know' % source)
        for name, off in zip(('-[BSAuditToken realToken]', '+[BSServiceConnection currentContext]', third), offsets.groups(), strict=True):
            add(source, name, off, True)
        for cls, sel, k, off in re.findall(r'methodOrigin\(objc_getClass\("(\w+)"\),@selector\(([\w:]+)\),(YES|NO),\s*"[^"]*",%s' % HEX, s):
            add(source, method(cls, sel, k), off, True)
    for cls, sel, k, off in re.findall(r'class:"(\w+)"\s*selector:@selector\(([\w:]+)\)\s*classMethod:(YES|NO) offset:%s' % HEX, text(LISTENER)):
        add(LISTENER, method(cls, sel, k), off, True)
    s = text(OUTPUT)   # QuartzCore's C functions are named as its symbol table names them: _CARenderServerStart
    field = dict(re.findall(r'&(_pc\w+)=dlsym\(_image,"(\w+)"\)', s) + re.findall(r'\(\*(\w+)\)\([^;]*?\)=dlsym\(_image,"(\w+)"\)', s)
                 + re.findall(r'(\w+)=\(\w+\)dlsym\(_image,"(\w+)"\)', s))
    for symbol, off in re.findall(r'LOAD\(\w+,"(\w+)",%s\)' % HEX, s) + re.findall(r'at\(&(\w+),_base,%s\)' % HEX, s):
        add(OUTPUT, '_' + symbol, off)
    for name, off in re.findall(r'at(?:Optional)?\(\(const void \*\)(\w+),_base,%s\)' % HEX, s):
        if name not in field:
            raise RowError('%s: no dlsym for %s' % (OUTPUT, name))
        add(OUTPUT, '_' + field[name], off)
    for cls, sel, k, off in (re.findall(r'M\("(\w+)","([\w:]+)","[^"]*",(YES|NO),%s\)' % HEX, s)
                             + re.findall(r'method\((\w+)\.class,"([\w:]+)","[^"]*",(YES|NO),_base,%s\)' % HEX, s)):
        add(OUTPUT, method(cls, sel, k), off)
    for sel, off in (re.findall(r'method\(host,"([\w:]+)","[^"]*",NO,_base,%s\)' % HEX, s) + re.findall(r'PM\("([\w:]+)","[^"]*",%s\)' % HEX, s)):
        add(OUTPUT, method('CALayerHost', sel), off)
    if unknown := sorted(set(re.findall(r'_base,%s' % HEX, s)) - {hex(k) for k in out[OUTPUT]}):
        raise RowError('%s: checks at %s have a form this scan does not know' % (OUTPUT, ', '.join(unknown)))
    # The other sources hold no long number but the places they check, so one that no form above has read is a check in another form.
    # (genuine_ca_output.m also holds the places of its patches. Eight digits are a mask or an instruction, no place in a framework.)
    for source in (SCENE, CLIENT, *LOADS, LISTENER, BRIDGE):
        code = re.sub(r'/\*.*?\*/|//[^\n]*', ' ', text(source), flags=re.S)
        if unknown := sorted({v for v in re.findall(r'\b0[xX][0-9a-fA-F]{4,7}(?![0-9a-fA-F])', code) if int(v, 16) not in out.get(source, {})}):
            raise RowError('%s: checks at %s have a form this scan does not know' % (source, ', '.join(unknown)))
    return out


def named_files(repo: Path = REPO) -> dict[str, list[str]]:
    """{source: the sha256 of each framework file it names}: every image a check asks for must have its counterpart in each build."""
    return {source: sorted(set(re.findall(r'@"([0-9a-f]{64})"', (repo / 'runtime' / source).read_text(encoding='utf-8'))))
            for source in (SCENE, CLIENT, *LOADS, LISTENER, BRIDGE, OUTPUT)}


def default_build() -> str:
    sys.path[:0] = [str(HERE)]
    import runtime_descriptor
    return runtime_descriptor.load_descriptor()['runtime']['build']


def tables(root: Path = ROWS) -> dict[str, dict]:
    """{build: document} of every cached/BUILD.json, checked."""
    out: dict[str, dict] = {}
    seen: dict[str, list[tuple[str, str | None, dict]]] = {}   # UUID -> (where, the cache's UUID, the image) of each build that has it
    for p in sorted(root.glob('*.json')):
        d = json.loads(p.read_text(encoding='utf-8'))
        if d.get('kind') != 'frostline-cached-images' or d.get('build') != p.stem:
            raise RowError('%s: not the rows of build %s' % (p.name, p.stem))
        if p.stem == default_build():
            raise RowError('%s: %s is the default runtime: its files are pinned, and rows would replace that by less' % (p.name, p.stem))
        if 'cache' in d and not re.fullmatch('[0-9a-f]{32}', str(d['cache'])):
            raise RowError('%s: expected the UUID of its library cache' % p.name)
        for install, image in d['images'].items():
            for where, in_cache, before in seen.setdefault(image['uuid'], []):
                if (before['file_sha256'], [r[:3] for r in before['methods']]) != (image['file_sha256'], [r[:3] for r in image['methods']]):
                    raise RowError('%s: %s: another table for the UUID of %s' % (p.name, install, where))
                if before['methods'] != image['methods'] and (not in_cache or not d.get('cache') or in_cache == d['cache']):
                    raise RowError('%s: %s: other first bytes than in %s, and nothing says which cache holds which' % (p.name, install, where))
            seen[image['uuid']].append(('%s: %s' % (p.name, install), d.get('cache'), image))
            if not re.fullmatch('[0-9a-f]{32}', image['uuid']) or not re.fullmatch('[0-9a-f]{64}', image['file_sha256']) or not install.startswith('/'):
                raise RowError('%s: %s: expected an install path, its UUID and the sha256 of the default file' % (p.name, install))
            was = [r[1] for r in image['methods']]
            if was != sorted(set(was), key=lambda v: int(v, 16)):
                raise RowError('%s: %s: one row per offset, in order' % (p.name, install))
            for row in image['methods']:
                if len(row) not in (3, 4) or not all(re.fullmatch('0x[0-9a-f]+', v) for v in row[1:3]) \
                        or (len(row) == 4 and not re.fullmatch('[0-9a-f]{64}', row[3])):
                    raise RowError('%s: %s: a row is [method, default offset, offset here, sha256 of its first bytes?]: %r' % (p.name, install, row))
        out[p.stem] = d
    return out


def selector(name: str) -> str:
    """The part that a category or a parent class does not change: ' selector]' of a method, all of a C symbol."""
    return name[0] + name[name.index(' '):] if ' ' in name else name


def missing(docs: dict[str, dict], want: dict[str, dict[int, tuple[str, bool]]], files: dict[str, list[str]]) -> list[str]:
    """What the sources check and a build has no row for, or a row of another method."""
    problems = []
    for build, d in docs.items():
        known = {image['file_sha256'] for image in d['images'].values()}
        problems += ['%s: no image for the framework file %s (%s)' % (build, h, source) for source, hs in files.items() for h in hs if h not in known]
        have = {(int(r[1], 16), r[0]): len(r) == 4 for image in d['images'].values() for r in image['methods']}
        for source, rows in want.items():
            for off, (name, code) in sorted(rows.items()):
                hit = [c for (at, n), c in have.items() if at == off and selector(n) == selector(name)]
                if not hit:
                    problems.append('%s: no row for %s at 0x%x (%s)' % (build, name, off, source))
                elif code and not all(hit):
                    problems.append('%s: %s at 0x%x has no sha256 of its first bytes (%s compares them)' % (build, name, off, source))
    return problems


def find(image: dict, name: str, offset: int) -> str:
    """The symbol at OFFSET of the default runtime's IMAGE that is NAME: the method itself, in a category of its class, or inherited
    from another class of the same image. '' when the offset holds another method."""
    here = [k for k, v in image['symbols'].items() if v - image['image_base'] == offset and selector(k) == selector(name)]
    cls = name[2:].split(' ', 1)[0]
    own = [k for k in here if re.match(r'.\[%s[ (]' % re.escape(cls), k)]
    return (own or here or [''])[0]


def scan(build: str, default_root: Path, cache: Path, want: dict[str, dict[int, tuple[str, bool]]]) -> dict:
    """The document of BUILD, from the default runtime's files and Apple's cache of BUILD."""
    sys.path[:0] = [str(HERE)]
    import runtime_anchor_scan as S
    old = {i: S.parse_macho(str(default_root) + i) for i in IMAGES}
    new = {i: S.parse_cache_image(cache, i) for i in IMAGES}
    rows: dict[str, dict[int, list[str]]] = {i: {} for i in IMAGES}
    for source, methods in want.items():
        for off, (name, code) in methods.items():
            hits = [(i, s) for i in IMAGES if (s := find(old[i], name, off))]
            if len(hits) != 1:
                raise RowError('%s: %s is not at 0x%x of the default runtime (%d places)' % (source, name, off, len(hits)))
            install, symbol = hits[0]
            at = new[install]['symbols'].get(symbol)
            if at is None:
                raise RowError('%s: %s has no %s' % (source, build, symbol))
            here = at - new[install]['image_base']
            row = rows[install].setdefault(off, [symbol, hex(off), hex(here)])
            if code and len(row) == 3:
                row.append(hashlib.sha256(new[install]['data'][here:here + CODE_BYTES]).hexdigest())
    return {'kind': 'frostline-cached-images', 'build': build, 'cache': cache_uuid(cache),
            'images': {i: {'uuid': new[i]['uuid'].hex(), 'file_sha256': hashlib.sha256(Path(str(default_root) + i).read_bytes()).hexdigest(),
                           'methods': [r for _, r in sorted(rows[i].items())]} for i in IMAGES}}


def cache_uuid(folder: Path) -> str:
    """The UUID in the header of the build's library cache (dyld_cache_format.h)."""
    with open(folder / 'dyld_sim_shared_cache_arm64', 'rb') as f:
        head = f.read(0x68)
    if head[:7] != b'dyld_v1' or not any(head[0x58:0x68]):
        raise RowError('%s: no library cache with a UUID' % folder)
    return head[0x58:0x68].hex()


def text_of(d: dict) -> str:
    """The document with one method per line."""
    lines = ['{', *(' "%s": %s,' % (k, json.dumps(d[k])) for k in ('kind', 'build', 'cache') if k in d), ' "images": {']
    images = list(d['images'].items())
    for n, (install, image) in enumerate(images):
        lines += ['  %s: {' % json.dumps(install), '   "uuid": %s,' % json.dumps(image['uuid']), '   "file_sha256": %s,' % json.dumps(image['file_sha256']), '   "methods": [']
        rows = image['methods']
        lines += ['    %s%s' % (json.dumps(r), ',' if k < len(rows) - 1 else '') for k, r in enumerate(rows)]
        lines += ['   ]', '  }%s' % (',' if n < len(images) - 1 else '')]
    return '\n'.join([*lines, ' }', '}']) + '\n'


def c_bytes(h: str) -> str:
    return '{' + ','.join('0x' + h[i:i + 2] for i in range(0, len(h), 2)) + '}'


def c_block(docs: dict[str, dict]) -> str:
    out, images = [BEGIN], []
    for build, d in sorted(docs.items()):
        for install, image in d['images'].items():
            table = 'fl_sites_%s_%s' % (build, install.rsplit('/', 1)[1])
            if image['methods']:
                out.append('static const struct fl_cached_site %s[] = {' % table)
                out += ['    {"%s", %s, %s, %d, %s},' % (r[0], r[1], r[2], len(r) == 4, c_bytes(r[3]) if len(r) == 4 else '{0}')
                        for r in image['methods']]
                out.append('};')
            images.append('    {"%s", "%s", "%s",\n     %s, %s, %d, %s},' % (build, install, image['file_sha256'], c_bytes(image['uuid']),
                                                                        table if image['methods'] else 'NULL', len(image['methods']), c_bytes(d['cache']) if 'cache' in d else '{0}'))
    return '\n'.join([*out, 'static const struct fl_cached_image fl_cached_images[] = {', *images, '};', END])


def with_block(text: str, block: str) -> str:
    if text.count(BEGIN) != 1 or text.count(END) != 1:
        raise RowError('%s: expected one generated block' % HEADER)
    return text.split(BEGIN)[0] + block + text.split(END)[1]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('wanted')
    s = sub.add_parser('scan')
    s.add_argument('build')
    s.add_argument('--default-root', type=Path, required=True, help="the default runtime's RuntimeRoot")
    s.add_argument('--cache', type=Path, required=True, help="the build's folder with dyld_sim_shared_cache_arm64")
    s.add_argument('--out', type=Path, help='default cached/BUILD.json')
    e = sub.add_parser('emit-c')
    g = e.add_mutually_exclusive_group(required=True)
    g.add_argument('--check', action='store_true')
    g.add_argument('--write', action='store_true')
    a = ap.parse_args(argv)
    if a.cmd == 'wanted':
        for source, rows in wanted().items():
            for off, (name, code) in sorted(rows.items()):
                print('%-58s 0x%-6x %s %s' % (source, off, 'code' if code else '    ', name))
        return 0
    if a.cmd == 'scan':
        out = a.out or ROWS / (a.build + '.json')
        out.parent.mkdir(exist_ok=True)
        if a.build == default_build():
            raise RowError('%s is the default runtime: its files are pinned' % a.build)
        d = scan(a.build, a.default_root, a.cache, wanted())
        out.write_text(text_of(d), encoding='utf-8')
        print('wrote %s: %d methods in %d images' % (out, sum(len(i['methods']) for i in d['images'].values()), len(d['images'])))
        return 0
    docs, p = tables(), REPO / HEADER
    problems, now = missing(docs, wanted(), named_files()), p.read_text(encoding='utf-8')
    new = with_block(now, c_block(docs))
    if a.write and new != now:
        p.write_text(new, encoding='utf-8')
        print('wrote ' + HEADER)
    elif new != now:
        problems.append('%s differs from the rows (run emit-c --write)' % HEADER)
    for line in problems:
        print('PROBLEM  ' + line)
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
