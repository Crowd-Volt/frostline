#!/usr/bin/env python3
"""The import-only kit: the same kit with no hash of an Apple file (runtime paths and sizes remain), no Apple download
address and no decrypt path.

  kit_variant.py import-only KIT --layer-inventory INVENTORY.jsonl.xz --apple-manifest MANIFEST.jsonl.xz
  kit_variant.py check KIT --apple-manifest MANIFEST.jsonl.xz [--apple-manifest ...] [--route import-only|download]

KIT is an unpacked sealed kit (the release's frostline-kit-*.tar, unpacked). `import-only` turns it into its import-only kit
in place and pins it again (stack/KIT-FILES.json, the content digest in stack/core.json and stack/KIT-VERSION.json,
KIT-MANIFEST.sha256), so one sealed kit gives both: the release ships the one the lawyer's answer allows.

The user brings the runtime (frostline setup --import-from). Setup checks the import by the runtime's fingerprint (the runtime
descriptor's pins.base_layer.inventory_sha256) and seals it; DESIGN-import-only.md has the reasoning.

`import-only` changes the kit:
  * removes the download route: frostline_fetch.py, frostline_stream.py, frostline_apfs.py, kit_native_prebuilt.py (build time
    only; it reads frostline_stream), the vendored ipsw, the pinned manifests and APFS layouts, tools.json's ipsw and Apple root
    CA rows, and each runtime descriptor's download facts (runtime_descriptor.DOWNLOAD_FIELDS); a descriptor that pins no
    fingerprint (no import can use it: iOS 27.2) is removed whole;
  * carries its own THIRD-PARTY-NOTICES (canon/stack/legal/THIRD-PARTY-NOTICES.import-only, which gen_legal.py writes beside
    the download kit's from components.json): no download-route component, file or claim;
  * tokenises the files that list Apple files with their hashes (TOKENISED): every sha256 of a file of the sealed runtime
    becomes `@L<n>@`, n its row in the runtime's canonical inventory, or `@U<n>@` where it is written in upper case (the
    trust store's certificates are named by their own sha256: Certificates.bundle/Anchors/<SHA256>.cer). frostline_derive puts the hashes back from the user's own
    sealed layer (whose inventory matched the fingerprint, so it holds exactly these hashes) and checks every result against
    the sha256 recorded here in derive/TOKENS.json; the transfer manifest ships uncompressed for the same reason.

`check` fails on anything of the download route or an Apple download address in KIT. With the runtime's manifest (the build
lab has it; an import-only check without it fails; --apple-manifest repeats, one per runtime) it also finds every Apple file
hash left in every file (AppleHashes: the manifests' hashes and those Frostline's own pin tables record for any build), written
in hex of either case, as 32 raw bytes or as a run of C byte literals; and each file must hold exactly the set import_only_allow.json lists for it (single identity pins of Apple files: in our
runtime code, and the two simruntime bundle plists outside RuntimeRoot that the tokenised receipts name; listed for the
lawyer): a pin cannot stand in for another, and one that goes away must leave the list. A recorded build output (RECORDED) is
listed under its step's name (its `steps` entry prebuilt:<name>/out0: how many records, and the pins each holds), since its
path changes with every rebuild, and may hold only hashes an allowed file of ours holds: it is that code compiled. It reads every member as it would be
read: through any layers of xz, gzip and bzip2, and a member it cannot open (zstd, damaged) is a problem.
"""
import argparse
import bz2
import gzip
import hashlib
import importlib.util
import io
import json
import lzma
import os
import re
import sys
import tarfile
import zipfile
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ALLOW = HERE / 'import_only_allow.json'
LEGAL = HERE.parent / 'legal'
NOTICES = 'THIRD-PARTY-NOTICES'   # the download kit's; gen_legal.py writes this kit's own beside it (NOTICES.import-only)

DROP_FILES = ('stack/tools/frostline_fetch.py', 'stack/tools/frostline_stream.py', 'stack/tools/frostline_apfs.py',
              'stack/tools/kit_native_prebuilt.py', 'infra/runtime-transfer/manifest.jsonl.xz')
DROP_TREES = ('stack/setup/manifests', 'stack/setup/layouts', 'stack/setup/vendor/ipsw')
DROP_TOOLS = ('ipsw', 'apple_root_ca')
TOKENS = 'derive/TOKENS.json'
# the recorded build outputs (toolchain steps, the dnssd build): stored under a key of their inputs, so any source change moves
# them. Allowed by the step's stable name instead (summed over its records), and only for hashes an allowed file of ours holds
RECORDED = re.compile(r'^(prebuilt)/[0-9a-f]{64}/(out[0-9]+)$|^(prebuilt-dnssd)/[0-9a-f]{64}/(build\.json)$')
TRANSFER_RAW = 'infra/runtime-transfer/manifest.jsonl'
# what lists Apple files with their hashes: tokenised, never shipped with a hash in it
TOKENISED = re.compile(r'^(derive/[^/]+/layout\.json|derive/[^/]+/files/receipt\.json|derive/runtime/receipt\.template\.json|'
                       r'infra/runtime-transfer/(receipt\.json|manifest\.jsonl))$')
# where Apple serves runtimes, keys and its root CA; and the download route's own words
FORBIDDEN = re.compile(rb'gdmf\.apple\.com|cdn-apple\.com|mesu\.apple\.com|swcdn\.apple\.com|download\.developer\.apple\.com|'
                       rb'devimages[a-z-]*\.apple\.com|apple\.com/appleca|ArchiveDecryptionKey|AssetAudience|'
                       rb'02d8e57e-dd1c-4090-aa50-b4ed2aef0062|dvtdownloadableindex')
# a sha256 in hex, either case: the check counts both and tokenise replaces both (a hash used as a file name is upper case)
HEX64 = re.compile(rb'(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])')
# a run of C byte literals (0x13, 0xe6, ...): Darling's tpidrro table writes each pinned file's sha256 so
CBYTES = re.compile(rb'(?:0[xX][0-9a-fA-F]{2}[\s,\\]*){32,}')
CBYTE = re.compile(rb'0[xX]([0-9a-fA-F]{2})')
# the pin tables of Frostline's own that record Apple file hashes of every runtime build, not only the manifest's
CANON = HERE.parents[1]
PIN_TABLES = ('darling/tpidrro-pins/*.json', 'stack/runtimes/*.json')
TOKEN = re.compile(rb'@([LU])([0-9]+)@')
# a compressed member's first bytes, and how to open it
LAYERS = ((re.compile(rb'\xfd7zXZ\x00'), lzma.decompress), (re.compile(rb'\x1f\x8b\x08'), gzip.decompress),
          (re.compile(rb'BZh[1-9]1AY&SY'), bz2.decompress), (re.compile(rb'\x28\xb5\x2f\xfd'), None))
# an archive's first bytes (zip, 7z, ar; tar's mark sits at 257): its members are not read, so the check refuses it
ARCHIVE = re.compile(rb'PK\x03\x04|7z\xbc\xaf\x27\x1c|!<arch>\n')


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def descriptor_module(kit: Path):
    p = kit / 'stack/runtimes/runtime_descriptor.py'
    spec = importlib.util.spec_from_file_location('kit_variant_runtime_descriptor', p)
    m = importlib.util.module_from_spec(spec)
    was, sys.dont_write_bytecode = sys.dont_write_bytecode, True   # no __pycache__ in the kit, which repin would then pin
    try:
        spec.loader.exec_module(m)
    finally:
        sys.dont_write_bytecode = was
    return m


def inventory_hashes(path: Path) -> list:
    """The runtime's canonical inventory, row by row: a file's sha256, else None."""
    return [json.loads(line).get('h') for line in lzma.decompress(Path(path).read_bytes()).splitlines()]


def unwrapped(data: bytes) -> bytes | None:
    """A member's bytes with its compression layers off (a gzip of an xz is two); None when a layer cannot be opened."""
    for _ in range(8):
        for magic, opener in LAYERS:
            if magic.match(data):
                try:
                    data = opener(data)
                except (TypeError, OSError, EOFError, ValueError, lzma.LZMAError, zlib.error):
                    return None
                break
        else:
            return data
    return None


def tokenise(data: bytes, index: dict) -> bytes:
    """Each runtime file's sha256 in DATA becomes @L<row>@, or @U<row>@ where it is written in upper case. A mixed-case one stays
    (hydrate could not give it back) and check counts it."""
    def one(m):
        h = m.group()
        n = index.get(h.lower().decode())
        if n is None or h not in (h.lower(), h.upper()):
            return h
        return b'@%s%d@' % (b'L' if h == h.lower() else b'U', n)
    return HEX64.sub(one, data)


def hydrate(data: bytes, hashes: list) -> bytes:
    """Put a tokenised file's hashes back (frostline_derive does the same from the user's sealed layer)."""
    def one(m):
        n = int(m.group(2))
        if n >= len(hashes) or not hashes[n]:
            raise ValueError('token %s names no file of the runtime' % m.group().decode())
        return (hashes[n].upper() if m.group(1) == b'U' else hashes[n]).encode()
    return TOKEN.sub(one, data)


XCT_LAYOUT = 'derive/additions-xct/layout.json'
XCT_RECEIPT = 'derive/additions-xct/files/receipt.json'


def strip_xcode(stage: Path) -> None:
    """No Xcode bytes are pinned: the XCTest layout's Xcode rows lose their hash and size, the receipt its Developer/ rows.
    frostline_derive then derives the XCTest tree from any Xcode from 26.6 on ("derived" form), as it does for an unpinned one."""
    xl = stage / XCT_LAYOUT
    if xl.is_file():
        layout = json.loads(xl.read_text())
        for e in layout['entries']:
            if e.get('src') == 'xcode':
                for k in ('h', 's', 'sha256', 'size'):
                    e.pop(k, None)
        xl.write_text(json.dumps(layout, separators=(',', ':')) + '\n')
    xr = stage / XCT_RECEIPT
    if xr.is_file():
        receipt = json.loads(xr.read_text())
        receipt['resources'] = [r for r in receipt['resources'] if not r['relative'].startswith('Developer/')]
        xr.write_text(json.dumps(receipt, indent=1, sort_keys=True) + '\n')


def compiled_from(kit: Path, rel: str) -> list[Path]:
    """the compiled files of the module REL that the kit builder put beside it (kit_pyc.py)"""
    module = kit / rel
    return sorted(module.parent.glob('__pycache__/%s.*.pyc' % module.stem)) if module.suffix == '.py' else []


def source_of(rel: str) -> str | None:
    """the module that REL is a compiled file of, None for any other file"""
    p = Path(rel)
    return str(p.parent.parent / (p.name.split('.')[0] + '.py')) if p.suffix == '.pyc' and p.parent.name == '__pycache__' else None


def make_import_only(stage: Path, layer_inventory: Path) -> dict:
    import_only_notices(stage, write=False)   # first: a kit of another checkout is refused before anything in it changes
    hashes = inventory_hashes(layer_inventory)
    index = {}
    for n, h in enumerate(hashes):
        if h:
            index.setdefault(h, n)
    removed = []
    # the transfer manifest ships uncompressed: an xz stream cannot be rebuilt byte for byte from hydrated text
    xz = stage / 'infra/runtime-transfer/manifest.jsonl.xz'
    if xz.is_file():
        (stage / TRANSFER_RAW).write_bytes(lzma.decompress(xz.read_bytes()))
    for rel in DROP_FILES:
        for p in [stage / rel, *compiled_from(stage, rel)]:
            if p.is_file():
                p.unlink()
                removed.append(str(p.relative_to(stage)))
    for rel in DROP_TREES:
        top = stage / rel
        if top.is_dir():
            for p in sorted(top.rglob('*'), key=lambda q: -len(q.parts)):
                if p.is_dir() and not p.is_symlink():
                    p.rmdir()
                else:
                    removed.append(str(p.relative_to(stage)))
                    p.unlink()
            top.rmdir()
    tools = stage / 'stack/setup/tools.json'
    table = json.loads(tools.read_text())
    for name in DROP_TOOLS:
        table['tools'].pop(name, None)
    tools.write_text(json.dumps(table, indent=2) + '\n')
    rd = descriptor_module(stage)
    for p, d in descriptors(stage):
        if not importable(d):
            p.unlink()
            removed.append(str(p.relative_to(stage)))
        else:
            p.write_text(json.dumps(rd.strip_download(d), indent=2) + '\n')
    strip_xcode(stage)
    tokens = {}
    for p in sorted(stage.rglob('*')):
        rel = str(p.relative_to(stage))
        if p.is_file() and not p.is_symlink() and TOKENISED.match(rel):
            data = p.read_bytes()
            out = tokenise(data, index)
            if out != data:
                p.write_bytes(out)
                tokens[rel] = {'sha256': sha(data), 'tokens': len(TOKEN.findall(out))}
    (stage / TOKENS).write_text(json.dumps({'kind': 'frostline-kit-tokens', 'route': 'import-only',
                                            'inventory_rows': len(hashes), 'files': tokens}, indent=1, sort_keys=True) + '\n')
    import_only_notices(stage)   # last: a run that failed before this can run again
    return {'removed': len(removed), 'tokenised': len(tokens), 'tokens': sum(t['tokens'] for t in tokens.values())}


def importable(descriptor: dict) -> bool:
    """Setup imports a runtime only by its fingerprint (pins.base_layer.inventory_sha256): a descriptor without one (iOS 27.2,
    partial) serves no import-only kit, and its pins (27.2's trampolines file hash) would ship for nothing."""
    return bool(((descriptor.get('pins') or {}).get('base_layer') or {}).get('inventory_sha256'))


def descriptors(kit: Path) -> list:
    out = [(p, json.loads(p.read_text())) for p in sorted((kit / 'stack/runtimes').glob('*.json'))]
    return [(p, d) for p, d in out if d.get('kind') == 'frostline-runtime-descriptor']


def import_only_notices(stage: Path, write: bool = True) -> None:
    """The kit's THIRD-PARTY-NOTICES become this kit's own (gen_legal.py writes both from components.json). The kit must carry
    this checkout's download notice (or, run again, its import-only one): the import-only one is then of the same release."""
    if (stage / NOTICES).read_bytes() not in ((LEGAL / NOTICES).read_bytes(), (LEGAL / (NOTICES + '.import-only')).read_bytes()):
        raise SystemExit('kit_variant: the kit\'s %s is not this checkout\'s: make the variant from the release\'s own checkout' % NOTICES)
    if write:
        (stage / NOTICES).write_bytes((LEGAL / (NOTICES + '.import-only')).read_bytes())


def download_notice_lines() -> list[str]:
    """What only the download kit's notice says (components.json): its own section B lines, its closing sentence, and the
    headers of the components only it holds."""
    d = json.loads((LEGAL / 'components.json').read_text())
    return (d['apple_derived_data']['download'] + d['apple_runtime']['download'].splitlines()
            + ['%s  %s' % (c['name'], c['version']) for c in d['run_kit'] if c.get('routes') == ['download']])


PIN_FILES = ('stack/KIT-FILES.json', 'stack/core.json', 'stack/KIT-VERSION.json', 'KIT-MANIFEST.sha256')


def repin(kit: Path, before: dict) -> str:
    """Pin KIT again after its files changed (labctl's overlay does the same): KIT-FILES.json lists every file but the pin files,
    its content digest is replaced in core.json and KIT-VERSION.json, and KIT-MANIFEST.sha256 lists the files as they are.
    BEFORE is KIT-FILES.json as sealed. Returns the new content digest."""
    files = {}
    for p in sorted(kit.rglob('*')):
        rel = str(p.relative_to(kit))
        if p.is_file() and not p.is_symlink() and rel not in PIN_FILES:
            files[rel] = sha(p.read_bytes())
    gone = set(before['files']) - set(files)
    new = set(files) - set(before['files'])
    content = sha(json.dumps(files, sort_keys=True).encode())
    old = before['content_sha256']
    (kit / 'stack/KIT-FILES.json').write_text(json.dumps(dict(before, files=files, content_sha256=content), indent=0,
                                                         sort_keys=True) + '\n')
    for rel in ('stack/core.json', 'stack/KIT-VERSION.json'):
        text = (kit / rel).read_text()
        if old not in text:
            raise SystemExit('kit_variant: %s does not carry the kit\'s content digest' % rel)
        text = text.replace(old, content).replace('"%s"' % old[:12], '"%s"' % content[:12])
        if rel == 'stack/core.json':   # a file the recipe pins by digest gets its new digest (as labctl's overlay does), but
            # not a derive file: the recipe pins a derived tree by the receipt frostline_derive makes, with the hashes put back
            for f in sorted(set(files) & set(before['files'])):
                if files[f] != before['files'][f] and not f.startswith(('derive/', 'infra/runtime-transfer/')):
                    text = text.replace('"%s"' % before['files'][f], '"%s"' % files[f])
        (kit / rel).write_text(text)
    m = kit / 'KIT-MANIFEST.sha256'
    if m.is_file():
        lines = []
        for line in m.read_text().splitlines():
            f = line.split()
            rel = f[1][2:] if len(f) == 2 and f[1].startswith('./') else None
            if rel is None:
                lines.append(line)
            elif rel not in gone:
                lines.append('%s  ./%s' % (sha((kit / rel).read_bytes()), rel))
        lines += ['%s  ./%s' % (files[rel], rel) for rel in sorted(new)]
        m.write_text('\n'.join(lines) + '\n')
    return content


def recorded_key(kit: Path, rel: str) -> str | None:
    """A recorded build output's allowance key: prebuilt:<step name>/out<i>, prebuilt-dnssd:build.json; None for any other file."""
    m = RECORDED.match(rel)
    if not m:
        return None
    if m.group(3):
        return 'prebuilt-dnssd:' + m.group(4)
    try:
        name = json.loads((kit / rel).with_name('meta.json').read_text())['name']
    except (OSError, ValueError, KeyError, TypeError):
        name = '?'   # no step name: its own allowance is none
    return 'prebuilt:%s/%s' % (name, m.group(2))


class AppleHashes:
    """The Apple file hashes the check counts: every non-empty file of each runtime manifest given, and every file hash
    Frostline's own pin tables record (PIN_TABLES: the Darling core's per-build tpidrro rows, the runtime descriptors' file
    pins), so a hash of a runtime the manifests do not cover (iOS 27.2) is counted too."""

    def __init__(self, manifests):
        self.hex = set()
        for manifest in manifests:
            for line in lzma.open(manifest, 'rt'):
                r = json.loads(line)
                if r.get('sha256') and r.get('size'):   # an empty file's hash names nothing of Apple's
                    self.hex.add(r['sha256'].encode())
        if self.hex:
            self.hex |= recorded_pins()
        self.raw = {bytes.fromhex(h.decode()) for h in self.hex}
        self.prefixes = {int.from_bytes(r[:8], sys.byteorder) for r in self.raw}

    def __bool__(self):
        return bool(self.hex)

    def in_text(self, data: bytes) -> set:
        return {h.lower() for h in HEX64.findall(data) if h.lower() in self.hex}

    def in_data(self, data: bytes) -> set:
        """Every Apple file hash DATA holds, as lower-case hex: written in hex (either case), as its 32 raw bytes (a table
        compiled into a binary), or as a run of C byte literals (that table's source)."""
        found = self.in_text(data) | self.in_raw(data)
        for run in CBYTES.findall(data):
            found |= self.in_raw(bytes(int(b, 16) for b in CBYTE.findall(run)))
        return found

    def in_raw(self, data: bytes) -> set:
        """Hashes held as raw bytes at any offset: each alignment's 8-byte words are looked up as hash prefixes (a set
        intersection, in C), and a prefix found is confirmed on all 32 bytes wherever it occurs."""
        found, view = set(), memoryview(data)
        for o in range(8):
            n = (len(data) - o) // 8
            if n < 4:
                break
            for word in self.prefixes.intersection(view[o:o + 8 * n].cast('Q')):
                head = word.to_bytes(8, sys.byteorder)
                i = data.find(head)
                while i >= 0:
                    if data[i:i + 32] in self.raw:
                        found.add(data[i:i + 32].hex().encode())
                    i = data.find(head, i + 1)
        return found


def recorded_pins() -> set:
    """The file hashes PIN_TABLES record (tpidrro rows' images, descriptors' trampolines, font, files that
    a view shows from their own place, and anchor images), lower-case hex."""
    out = set()
    for pattern in PIN_TABLES:
        for p in sorted(CANON.glob(pattern)):
            d = json.loads(p.read_text())
            hashes = [i.get('sha256') for i in d.get('images', [])]
            tr = ((d.get('pins') or {}).get('additions') or {}).get('trampolines') or {}
            hashes += [tr.get('sha256'), ((d.get('pins') or {}).get('font') or {}).get('sha256')] + [a.get('image_sha256') for a in d.get('patch_anchors', [])]
            hashes += [f.get('sha256') for f in (d.get('pins') or {}).get('files_in_view') or []]
            out |= {h.encode() for h in hashes if isinstance(h, str) and re.fullmatch('[0-9a-f]{64}', h) and h.strip('0')}
    return out


def check(kit: Path, apple_manifests=(), route: str = 'import-only') -> list[str]:
    """Problems with KIT as an import-only kit ([] = none). The download kit is checked only for its own shape."""
    problems = []
    rd = descriptor_module(kit)
    routes = {p.name: rd.download_route(json.loads(p.read_text())) for p in (kit / 'stack/runtimes').glob('*.json')}
    if route == 'download':
        return ['%s: not a download descriptor' % n for n, r in routes.items() if r is not True]
    problems += ['stack/runtimes/%s: carries download facts' % n for n, r in routes.items() if r is not False]
    problems += ['stack/runtimes/%s: pins no fingerprint, so no import can use it (kit_variant drops it)' % p.name
                 for p, d in descriptors(kit) if not importable(d)]
    problems += ['%s: part of the download route' % rel for rel in DROP_FILES if (kit / rel).exists()]
    problems += ['%s: compiled from a part of the download route' % p.relative_to(kit) for rel in DROP_FILES for p in compiled_from(kit, rel)]
    problems += ['%s: part of the download route' % rel for rel in DROP_TREES if (kit / rel).exists()]
    table = json.loads((kit / 'stack/setup/tools.json').read_text())['tools']
    problems += ['stack/setup/tools.json: has the %s row' % n for n in DROP_TOOLS if n in table]
    if not (kit / TOKENS).is_file():
        problems.append(TOKENS + ': missing (frostline_derive cannot put the hashes back)')
    notice = (kit / NOTICES).read_text(errors='replace') if (kit / NOTICES).is_file() else ''
    if not notice:
        problems.append(NOTICES + ': missing')
    problems += ['%s: says what only the download kit holds or does: %s' % (NOTICES, line[:80])
                 for line in download_notice_lines() if line in notice]
    problems += ['%s: names %s, part of the download route' % (NOTICES, rel) for rel in DROP_FILES + DROP_TREES
                 if './' + rel in notice]
    apple = AppleHashes(apple_manifests)
    if not apple_manifests:
        problems.append('no --apple-manifest: the Apple file hashes left in the kit cannot be counted')
    allow, steps = allowances(ALLOW)   # apart: a file named like a step gets no step's share
    held, records = {}, {}
    for p in sorted(kit.rglob('*')):
        rel = str(p.relative_to(kit))
        named = rel + ('\0' + os.readlink(p) if p.is_symlink() else '')   # a name or link target is never an allowed pin
        if apple and apple.in_text(named.encode()):
            problems.append('%s: names an Apple file by its hash (in its path or link target)' % rel)
        if not p.is_file() or p.is_symlink():
            continue
        data = unwrapped(p.read_bytes())
        if data is None:
            problems.append('%s: compressed in a way this check cannot open' % rel)
            continue
        if ARCHIVE.match(data) or data[257:262] == b'ustar':
            problems.append('%s: an archive this check cannot read inside' % rel)
            continue
        for m in sorted(set(FORBIDDEN.findall(data))):
            problems.append('%s: %s' % (rel, m.decode(errors='replace')))
        if rel == XCT_LAYOUT and any(e.get('src') == 'xcode' and (e.get('h') or e.get('sha256'))
                                     for e in json.loads(data)['entries']):
            problems.append('%s: pins Xcode file hashes' % rel)
        if rel == XCT_RECEIPT and any(r['relative'].startswith('Developer/') for r in json.loads(data)['resources']):
            problems.append('%s: lists Xcode files' % rel)
        if TOKENISED.match(rel) and rel.endswith('layout.json'):
            for e in json.loads(data).get('entries', []):
                h = e.get('h') or e.get('sha256')
                if str(e.get('src', '')).startswith('layer:') and h and not str(h).startswith('@L'):
                    problems.append('%s: %s keeps the hash of a runtime file' % (rel, e.get('p') or e.get('path')))
                    break
        if apple:
            pins = apple.in_data(data)
            if (module := source_of(rel)) and (kit / module).is_file():
                pins -= apple.in_data((kit / module).read_bytes())   # it is that module compiled, whose own allowance is asked for
            key = recorded_key(kit, rel)
            if key and pins:
                records.setdefault(key, []).append((rel, pins))
            elif pins:
                held[rel] = pins
    if apple:
        problems += pin_problems(held, records, allow, steps)
    return problems


def check_source(tarball: Path, apple_manifests, core_pins: set) -> list[str]:
    """Problems with the Darling source tarball (frostline-darling-source-*.tar.xz; release_check.py runs this before a release
    is tagged; [] = none). It is the complete corresponding source of the core's binaries, so it holds the pin table they
    compile (Darling patch D227 writes each pinned file's sha256 as C byte literals). It may hold only the Apple file hashes
    CORE_PINS names: those the same kit's core binaries hold (counted there by `check` against import_only_allow.json), so
    the rule comes from the release's own files, not from the checkout that runs it. Every member is read as the kit check
    reads one (names, link targets, compression layers), and so is every member of a zip or tar in it."""
    if not apple_manifests:
        return ['no runtime manifest: the Apple file hashes in the source tarball cannot be counted']
    apple = AppleHashes(apple_manifests)
    problems, held = [], {}

    def read(rel: str, data: bytes, depth: int = 0) -> None:
        data = unwrapped(data)
        if data is None or depth > 4:
            problems.append('%s: compressed or nested in a way this check cannot open' % rel)
            return
        try:
            if data.startswith(b'PK\x03\x04'):
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    for info in z.infolist():
                        name(rel + '!' + info.filename, '')
                        if not info.is_dir():
                            read(rel + '!' + info.filename, z.read(info), depth + 1)
                return
            if data[257:262] == b'ustar':
                with tarfile.open(fileobj=io.BytesIO(data)) as t:
                    members(t, rel + '!', depth + 1)
                return
        except (zipfile.BadZipFile, tarfile.TarError, RuntimeError, NotImplementedError, OSError, EOFError, ValueError,
                lzma.LZMAError, zlib.error) as e:   # damaged, encrypted, a compression zipfile lacks
            problems.append('%s: an archive this check cannot read inside (%s)' % (rel, e))
            return
        if ARCHIVE.match(data):
            problems.append('%s: an archive this check cannot read inside' % rel)
            return
        pins = apple.in_data(data)
        if pins:
            held[rel] = held.get(rel, set()) | pins

    def name(rel: str, link: str) -> None:
        if apple.in_text((rel + '\0' + link).encode()):
            problems.append('%s: names an Apple file by its hash (in its path or link target)' % rel)

    def members(t: tarfile.TarFile, prefix: str, depth: int) -> None:
        for m in t:
            rel = prefix + m.name.removeprefix('./')
            name(rel, m.linkname or '')
            if m.isfile():
                read(rel, t.extractfile(m).read(), depth)

    try:
        with tarfile.open(tarball) as t:
            members(t, '', 0)
    except (tarfile.TarError, OSError, EOFError, lzma.LZMAError, zlib.error) as e:
        return problems + ['%s: cannot be read as a tarball (%s)' % (tarball.name, e)]
    problems += ['%s: %d Apple file hashes that no core binary of the kit holds (the source holds only what it compiles into '
                 'them)' % (rel, len(pins - core_pins)) for rel, pins in sorted(held.items()) if pins - core_pins]
    return problems


def allowances(path: Path) -> tuple[dict, dict]:
    """import_only_allow.json as sets: {file: pins}, {step: (records, pins)}; pins are lower-case hex bytes."""
    listed = json.loads(path.read_text()) if path.is_file() else {}
    files = {rel: {h.encode() for h in pins} for rel, pins in listed.get('files', {}).items()}
    steps = {key: (v['records'], {h.encode() for h in v['pins']}) for key, v in listed.get('steps', {}).items()}
    return files, steps


def pin_problems(held: dict, records: dict, allow: dict, steps: dict) -> list[str]:
    """Every file holds exactly the pins listed for it, and every step exactly its number of records, each with exactly the
    step's pins: no pin can stand in for another, and a pin or record that went away takes its allowance with it. A record
    may only repeat pins that a listed file of ours holds (it is that code compiled)."""
    problems, source_pins = [], set()
    for rel in sorted(set(held) | set(allow)):
        pins, ok = held.get(rel, set()), allow.get(rel, set())
        if pins - ok:
            problems.append('%s: %d Apple file hashes beyond its allowance (import_only_allow.json)' % (rel, len(pins - ok)))
        if ok - pins:
            problems.append('%s: %d allowed Apple file hashes it no longer holds: remove them from import_only_allow.json'
                            % (rel, len(ok - pins)))
        source_pins |= pins & ok
    for key in sorted(set(records) | set(steps)):
        n, ok = steps.get(key, (0, set()))
        recs = records.get(key, [])
        if len(recs) != n:
            problems.append('%s: %d records hold Apple file hashes, %d allowed (import_only_allow.json steps)' % (key, len(recs), n))
        for rel, pins in sorted(recs):
            if pins - ok:
                problems.append('%s (%s): %d Apple file hashes beyond its step\'s allowance' % (rel, key, len(pins - ok)))
            if ok - pins:
                problems.append('%s (%s): %d of its step\'s allowed Apple file hashes it does not hold: correct '
                                'import_only_allow.json' % (rel, key, len(ok - pins)))
            if pins - source_pins:
                problems.append('%s: %d Apple file hashes that no allowed file of the kit holds (a recorded build may only '
                                'repeat the identity pins of our code)' % (rel, len(pins - source_pins)))
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    m = sub.add_parser('import-only', help='turn an unpacked sealed kit into its import-only kit, pinned again')
    m.add_argument('kit', type=Path)
    m.add_argument('--layer-inventory', type=Path, required=True, help="the sealed runtime's inventory.jsonl.xz")
    m.add_argument('--apple-manifest', type=Path, action='append', required=True,
                   help="a runtime's full manifest (repeatable): check the result against it")
    c = sub.add_parser('check', help='check a kit (a folder) for the route it claims')
    c.add_argument('kit', type=Path)
    c.add_argument('--apple-manifest', type=Path, action='append', default=[],
                   help="a runtime's full manifest (repeatable): count every Apple file hash left (import-only: required)")
    c.add_argument('--route', choices=('import-only', 'download'), default='import-only')
    a = ap.parse_args(argv)
    kit = a.kit.resolve()
    if a.cmd == 'import-only':
        before = json.loads((kit / 'stack/KIT-FILES.json').read_text())
        res = make_import_only(kit, a.layer_inventory)
        res['content_sha256'] = repin(kit, before)
        problems = check(kit, a.apple_manifest)
        res['problems'] = len(problems)
    else:
        problems = check(kit, a.apple_manifest, a.route)
        res = {'kit': str(a.kit), 'route': a.route, 'problems': len(problems)}
    for p in problems[:200]:
        print('kit_variant: ' + p, file=sys.stderr)
    print(json.dumps(res))
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
