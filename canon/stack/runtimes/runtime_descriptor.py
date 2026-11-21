#!/usr/bin/env python3
"""Runtime descriptor loader and validator for Frostline's iOS simulator runtime.

The canonical source of a runtime's identity is one JSON file per runtime under this folder
(``canon/stack/runtimes/<key>.json``).  This module is the only thing callers should import:
it validates the descriptor and exposes the version, build, SDK, path and anchor values.

Backward-compatible fallback
----------------------------
A checkout that predates the descriptor (or a cherry-pick that carries only this module) still
works: when the JSON is missing, :func:`load_descriptor` builds an equivalent descriptor from
``canon/stack/tools/frostline_setup.BUILDS`` and ``canon/stack/core.json``.  The fallback is
marked ``fallback: true`` and carries no patch anchors, so anchor consumers see an empty list
rather than a silent wrong offset.

No Apple bytes: the descriptor stores identifiers, hashes, relative paths and measured offsets
only.

CLI (diagnostic)::

    python3 canon/stack/runtimes/runtime_descriptor.py show
    python3 canon/stack/runtimes/runtime_descriptor.py show --key ios-26.5-23F77-arm64
    python3 canon/stack/runtimes/runtime_descriptor.py validate [--path FILE]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path

DESCRIPTOR_DIR = Path(__file__).resolve().parent
REPO = DESCRIPTOR_DIR.parents[2]          # canon/stack/runtimes -> repo root
DEFAULT_KEY = 'ios-26.5-23F77'
SCHEMA_VERSION = 1
# The setup cache directory carries the arch suffix; the descriptor is named for the runtime
# identity only.  Both spellings load the same document.
KEY_ALIASES = {'ios-26.5-23F77-arm64': 'ios-26.5-23F77'}
LEGACY_SETUP_KEYS = {v: k for k, v in KEY_ALIASES.items()}
KIND = 'frostline-runtime-descriptor'

ALLOWED_ARCHES = frozenset({'arm64', 'arm64e', 'x86_64', 'armv7', 'armv7s'})
ALLOWED_ANCHOR_KINDS = frozenset({
    'uuid_symbol_pattern', 'uuid_sha256_pattern', 'image_sha256_symbol_pattern',
    'symbol_pattern', 'symbol_offset', 'image_offset', 'objc_method_offset',
})
ALLOWED_DYLD_MODES = frozenset({'optional', 'required', 'disabled'})

_VERSION_RE = re.compile(r'^\d+(?:\.\d+)*$')
_BUILD_RE = re.compile(r'^[0-9][0-9A-Za-z]*$')
_KEY_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')
_HEX64_RE = re.compile(r'^[0-9a-f]{64}$')
_SOURCE_RE = re.compile(r'^[^:\n]+:\d+$')


class DescriptorError(Exception):
    """A descriptor cannot be loaded or is structurally invalid."""


# ---------------------------------------------------------------------------------------------
# Loading


def canonical_key(key: str = DEFAULT_KEY) -> str:
    return KEY_ALIASES.get(key, key)


def descriptor_path(key: str = DEFAULT_KEY) -> Path:
    """Path of the descriptor for *key* (it need not exist)."""
    if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
        raise DescriptorError('invalid runtime descriptor key')
    return DESCRIPTOR_DIR / (canonical_key(key) + '.json')


def available_keys() -> list[str]:
    """Descriptor keys present on disk, sorted; excludes the drift baseline."""
    out = []
    for p in sorted(DESCRIPTOR_DIR.glob('*.json')):
        if p.name.endswith('-baseline.json') or p.name == 'version-audit-baseline.json':
            continue
        out.append(p.stem)
    return out


def _read_json(path: Path) -> dict:
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except OSError as e:
        raise DescriptorError('cannot read %s: %s' % (path, e)) from e
    except ValueError as e:
        raise DescriptorError('%s is not JSON: %s' % (path, e)) from e
    if not isinstance(data, dict):
        raise DescriptorError('%s is not a JSON object' % path)
    return data


def load_descriptor(key: str | None = None, path: str | Path | None = None) -> dict:
    """Load and validate a descriptor; fall back to ``frostline_setup.BUILDS`` when absent.

    ``key`` defaults to :data:`DEFAULT_KEY`; an explicit ``path`` wins over ``key``.
    """
    if path is not None:
        p = Path(path)
        if not p.is_absolute():
            p = REPO / p
        data = _read_json(p)
        problems = validate_descriptor(data)
        if problems:
            raise DescriptorError('%s: %s' % (p, '; '.join(problems)))
        return data

    k = canonical_key(key or DEFAULT_KEY)
    p = descriptor_path(k)
    if p.is_file():
        data = _read_json(p)
        problems = validate_descriptor(data)
        if problems:
            raise DescriptorError('%s: %s' % (p, '; '.join(problems)))
        return data
    return fallback_descriptor(k)


def _load_setup_module():
    """Import ``frostline_setup`` by path (no sys.path side effect)."""
    tool = REPO / 'canon/stack/tools/frostline_setup.py'
    if not tool.is_file():
        return None
    spec = importlib.util.spec_from_file_location('_frostline_setup_for_descriptor', tool)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception:                     # a broken tool must not take the loader down
        return None
    return module


def _core_runtime_base() -> dict:
    p = REPO / 'canon/stack/core.json'
    if not p.is_file():
        return {}
    try:
        d = _read_json(p)
    except DescriptorError:
        return {}
    rb = d.get('runtime_base')
    return rb if isinstance(rb, dict) else {}


def fallback_descriptor(key: str | None = None) -> dict:
    """Build a schema-valid descriptor from the legacy pins (no anchors).

    Raises :class:`DescriptorError` only when the legacy pins cannot be read either: a checkout
    that has neither the descriptor nor ``frostline_setup`` is not a Frostline checkout.
    """
    k = canonical_key(key or DEFAULT_KEY)
    setup = _load_setup_module()
    row = None
    if setup is not None:
        row = getattr(setup, 'BUILDS', {}).get(LEGACY_SETUP_KEYS.get(k, k))
    rb = _core_runtime_base()
    if row is None:
        if k != canonical_key(DEFAULT_KEY) or not rb:
            raise DescriptorError('no descriptor at %s and no legacy pins to fall back to' % descriptor_path(k))
    row = dict(row or {})
    version = row.get('version') or rb.get('runtime_version') or ''
    build = row.get('build') or rb.get('runtime_build') or ''
    arch = row.get('arch') or 'arm64'
    data = {
        'kind': KIND,
        'schema_version': SCHEMA_VERSION,
        'key': k,
        'label': '%s %s (%s) %s (fallback)' % (row.get('platform', 'iOS'), version, build, arch),
        'fallback': True,
        'runtime': {
            'platform': row.get('platform', 'iOS'),
            'version': version,
            'build': build,
            'arch': arch,
            'mach_o_cpu': int(row.get('mach_o_cpu') or 16777228),
            'dvt_identifier': row.get('dvt_identifier', ''),
            'asset_type': row.get('asset_type', ''),
            'asset_audience': row.get('asset_audience', ''),
            'volume_runtime_root': row.get('volume_runtime_root', ''),
            'cache_key': rb.get('path', '').rstrip('/').rsplit('/', 1)[-1] if rb.get('path') else k,
            'runtime_bytes': int(row.get('runtime_bytes') or rb.get('bytes') or 0),
            'manifest': {
                'path': row.get('manifest', ''),
                'sha256': row.get('manifest_sha256') or rb.get('manifest_sha256') or ('0' * 64),
                'prefix': row.get('manifest_prefix', 'Contents/Resources/RuntimeRoot/'),
            },
            'archive': {
                'bytes': int(row.get('archive_bytes') or 0),
                'sha256': row.get('archive_sha256') or ('0' * 64),
                'dmg_member': row.get('dmg_member', ''),
                'dmg_bytes': int(row.get('dmg_bytes') or 0),
            },
            'apfs_layout': {
                'path': row.get('apfs_layout', ''),
                'sha256': row.get('apfs_layout_sha256') or ('0' * 64),
            },
            'sdk': {
                'version': version,
                'build': '',            # unknown in the legacy pins; the runtime build is not the SDK build
                'link_min_version': '15.1',
                'link_sdk_version': version,
                'note': 'fallback: the SDK build is not recorded in frostline_setup.BUILDS',
            },
        },
        'dyld_cache': {
            'mode': 'optional',
            'root_relative': 'System/Library/Caches/com.apple.dyld',
            'builder': 'update_dyld_sim_shared_cache',
            'builder_sim': 'update_dyld_sim_shared_cache.sim',
            'order_files': ['dylib-order.txt', 'dirty-data-segments-order.txt'],
            'cache_stem': 'dyld_sim_shared_cache_' + arch,
            'suffixes': ['.dylddata', '.dylddata.D', '.symbols', '.map'],
        },
        'daemons': {'default_route': [], 'services_opt_in': [], 'view_services': [], 'hosted': []},
        'frameworks': {'host_frameworks': [], 'xpc_services': [], 'native_build_frameworks': []},
        'patch_anchors': [],
        'audit': {
            'roots': ['canon/stack', 'canon/darling', 'runtime'],
            'code_extensions': ['.py', '.m', '.c', '.h', '.mm', '.sh', '.S'],
            'ignore_globs': ['canon/stack/runtimes/', '*/tests/*', '*/fixtures/*', '*/observed/*',
                             '*/receipts/*', '*/metadata/*', '*/docs/*'],
            'version_patterns': ['26\\.5', '23F77', 'ios-26\\.5', 'ios26\\.5', '26_5'],
            'offset_pattern': '0x[0-9a-fA-F]{5,}',
        },
    }
    problems = validate_descriptor(data)
    if problems:
        raise DescriptorError('fallback descriptor for %s is invalid: %s' % (k, '; '.join(problems)))
    return data


# ---------------------------------------------------------------------------------------------
# Validation


def _need(problems: list[str], where: str, value, *, kinds=(str,), nonempty=True):
    if not isinstance(value, kinds):
        problems.append('%s: expected %s, got %s' % (where, '/'.join(k.__name__ for k in kinds), type(value).__name__))
        return False
    if nonempty and isinstance(value, str) and not value:
        problems.append('%s: must not be empty' % where)
        return False
    return True


def validate_descriptor(d: dict) -> list[str]:
    """Return a list of problems (empty means valid). Never raises."""
    p: list[str] = []
    if not isinstance(d, dict):
        return ['descriptor: expected a JSON object']

    if d.get('kind') != KIND:
        p.append('kind: expected %r, got %r' % (KIND, d.get('kind')))
    if d.get('schema_version') != SCHEMA_VERSION:
        p.append('schema_version: expected %d, got %r' % (SCHEMA_VERSION, d.get('schema_version')))
    if not _need(p, 'key', d.get('key')) or not _KEY_RE.match(str(d.get('key'))):
        p.append('key: expected [A-Za-z0-9][A-Za-z0-9._-]*, got %r' % (d.get('key'),))
    if not _need(p, 'label', d.get('label')):
        pass

    rt = d.get('runtime')
    if not isinstance(rt, dict):
        p.append('runtime: expected an object')
        rt = {}
    version = rt.get('version')
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        p.append('runtime.version: expected dotted digits, got %r' % (version,))
    build = rt.get('build')
    if not isinstance(build, str) or not _BUILD_RE.match(build):
        p.append('runtime.build: expected letters/digits starting with a digit, got %r' % (build,))
    if rt.get('arch') not in ALLOWED_ARCHES:
        p.append('runtime.arch: expected one of %s, got %r' % (sorted(ALLOWED_ARCHES), rt.get('arch')))
    if rt.get('platform') not in ('iOS', 'tvOS', 'watchOS', 'visionOS'):
        p.append('runtime.platform: unexpected %r' % (rt.get('platform'),))
    if not isinstance(rt.get('mach_o_cpu'), int):
        p.append('runtime.mach_o_cpu: expected int, got %r' % (rt.get('mach_o_cpu'),))
    for field in ('dvt_identifier', 'asset_type', 'asset_audience', 'volume_runtime_root', 'cache_key'):
        _need(p, 'runtime.' + field, rt.get(field), nonempty=field in ('volume_runtime_root', 'cache_key'))
    if isinstance(rt.get('volume_runtime_root'), str) and rt['volume_runtime_root'].startswith('/'):
        p.append('runtime.volume_runtime_root: must be relative (no leading /)')
    if not isinstance(rt.get('runtime_bytes'), int) or rt.get('runtime_bytes', 0) < 0:
        p.append('runtime.runtime_bytes: expected a non-negative int')

    manifest = rt.get('manifest')
    if not isinstance(manifest, dict):
        p.append('runtime.manifest: expected an object')
    else:
        _need(p, 'runtime.manifest.path', manifest.get('path'))
        if not _HEX64_RE.match(str(manifest.get('sha256', ''))):
            p.append('runtime.manifest.sha256: expected 64 lowercase hex chars')
        if not isinstance(manifest.get('prefix'), str) or not manifest.get('prefix', '').endswith('/'):
            p.append('runtime.manifest.prefix: must end with /')

    archive = rt.get('archive')
    if not isinstance(archive, dict):
        p.append('runtime.archive: expected an object')
    else:
        if not isinstance(archive.get('bytes'), int) or archive.get('bytes', 0) <= 0:
            p.append('runtime.archive.bytes: expected a positive int')
        if not _HEX64_RE.match(str(archive.get('sha256', ''))):
            p.append('runtime.archive.sha256: expected 64 lowercase hex chars')
        _need(p, 'runtime.archive.dmg_member', archive.get('dmg_member'), nonempty=False)

    apfs = rt.get('apfs_layout')
    if not isinstance(apfs, dict):
        p.append('runtime.apfs_layout: expected an object')
    else:
        _need(p, 'runtime.apfs_layout.path', apfs.get('path'), nonempty=False)
        if not _HEX64_RE.match(str(apfs.get('sha256', ''))):
            p.append('runtime.apfs_layout.sha256: expected 64 lowercase hex chars')

    sdk = rt.get('sdk')
    if not isinstance(sdk, dict):
        p.append('runtime.sdk: expected an object')
    else:
        if not isinstance(sdk.get('version'), str) or not _VERSION_RE.match(sdk.get('version', '')):
            p.append('runtime.sdk.version: expected dotted digits')
        if sdk.get('build') and not _BUILD_RE.match(str(sdk.get('build'))):
            p.append('runtime.sdk.build: expected letters/digits starting with a digit')
        for field in ('link_min_version', 'link_sdk_version'):
            if not isinstance(sdk.get(field), str) or not _VERSION_RE.match(sdk.get(field, '')):
                p.append('runtime.sdk.%s: expected dotted digits' % field)

    dyld = d.get('dyld_cache')
    if not isinstance(dyld, dict):
        p.append('dyld_cache: expected an object')
    else:
        if dyld.get('mode') not in ALLOWED_DYLD_MODES:
            p.append('dyld_cache.mode: expected one of %s, got %r' % (sorted(ALLOWED_DYLD_MODES), dyld.get('mode')))
        _need(p, 'dyld_cache.root_relative', dyld.get('root_relative'))
        _need(p, 'dyld_cache.builder', dyld.get('builder'))
        for field in ('order_files', 'suffixes'):
            v = dyld.get(field)
            if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
                p.append('dyld_cache.%s: expected a list of non-empty strings' % field)

    daemons = d.get('daemons')
    if not isinstance(daemons, dict):
        p.append('daemons: expected an object')
        daemons = {}
    for group in ('default_route', 'services_opt_in', 'view_services', 'hosted'):
        items = daemons.get(group, [])
        if not isinstance(items, list):
            p.append('daemons.%s: expected a list' % group)
            continue
        seen = set()
        for i, item in enumerate(items):
            where = 'daemons.%s[%d]' % (group, i)
            if not isinstance(item, dict):
                p.append('%s: expected an object' % where)
                continue
            _need(p, where + '.service', item.get('service'))
            _need(p, where + '.reason', item.get('reason'), nonempty=False)
            svc = item.get('service', '')
            if isinstance(svc, str) and svc and not svc.startswith('com.apple.'):
                p.append('%s.service: expected an Apple service label, got %r' % (where, svc))
            if svc in seen:
                p.append('%s.service: duplicate %r' % (where, svc))
            seen.add(svc)

    anchors = d.get('patch_anchors')
    if not isinstance(anchors, list):
        p.append('patch_anchors: expected a list')
        anchors = []
    ids = set()
    for i, a in enumerate(anchors):
        where = 'patch_anchors[%d]' % i
        if not isinstance(a, dict):
            p.append('%s: expected an object' % where)
            continue
        aid = a.get('id')
        if not isinstance(aid, str) or not aid:
            p.append('%s.id: expected a non-empty string' % where)
        elif aid in ids:
            p.append('%s.id: duplicate %r' % (where, aid))
        ids.add(aid)
        _need(p, where + '.library', a.get('library'))
        _need(p, where + '.symbol', a.get('symbol'))
        if a.get('symbol_mangled') is not None:
            _need(p, where + '.symbol_mangled', a.get('symbol_mangled'))
        kind = a.get('kind')
        if kind not in ALLOWED_ANCHOR_KINDS:
            p.append('%s.kind: expected one of %s, got %r' % (where, sorted(ALLOWED_ANCHOR_KINDS), kind))
        if a.get('uuid') is not None and not re.match(r'^[0-9a-f]{32}$', str(a.get('uuid'))):
            p.append('%s.uuid: expected 32 lowercase hex chars' % where)
        for field in ('image_sha256', 'pattern_sha256'):
            if a.get(field) is not None and not _HEX64_RE.match(str(a.get(field))):
                p.append('%s.%s: expected 64 lowercase hex chars' % (where, field))
        hint = a.get('offset_hint')
        hint_hex = a.get('offset_hint_hex')
        if kind in ('image_offset', 'objc_method_offset', 'uuid_sha256_pattern') and hint is None:
            p.append('%s.offset_hint: required for %s' % (where, kind))
        if kind == 'image_offset' and not (a.get('uuid') or a.get('image_sha256')):
            p.append('%s: image_offset requires an image UUID or SHA-256' % where)
        if a.get('site_type', 'code') not in ('code', 'data'):
            p.append('%s.site_type: expected code or data' % where)
        site_pos = a.get('site_position', 'entry')
        if site_pos not in ('entry', 'interior'):
            p.append('%s.site_position: expected entry or interior' % where)
        sym_off = a.get('symbol_offset')
        sym_off_hex = a.get('symbol_offset_hex')
        if sym_off is not None or sym_off_hex is not None:
            if site_pos != 'interior':
                p.append('%s.symbol_offset: only valid when site_position is interior' % where)
            if not isinstance(sym_off, int) or isinstance(sym_off, bool) or sym_off <= 0:
                p.append('%s.symbol_offset: expected a positive int' % where)
            if not isinstance(sym_off_hex, str) or not re.match(r'^0x[0-9a-f]+$', sym_off_hex):
                p.append('%s.symbol_offset_hex: expected lowercase 0x hex' % where)
            elif isinstance(sym_off, int) and not isinstance(sym_off, bool) and sym_off != int(sym_off_hex, 16):
                p.append('%s.symbol_offset (%d) disagrees with symbol_offset_hex (%s)'
                         % (where, sym_off, sym_off_hex))
        if hint is not None:
            if not isinstance(hint, int) or isinstance(hint, bool) or hint < 0:
                p.append('%s.offset_hint: expected a non-negative int' % where)
            if not isinstance(hint_hex, str) or not re.match(r'^0x[0-9a-f]+$', hint_hex):
                p.append('%s.offset_hint_hex: expected lowercase 0x hex' % where)
            elif hint != int(hint_hex, 16):
                p.append('%s.offset_hint (%d) disagrees with offset_hint_hex (%s)'
                         % (where, hint, hint_hex))
        if a.get('pattern_hex') is not None:
            words = str(a.get('pattern_hex')).split()
            if not words:
                p.append('%s.pattern_hex: empty' % where)
            else:
                try:
                    raw = [int(w, 16) for w in words]
                except ValueError:
                    p.append('%s.pattern_hex: not hex words' % where)
                else:
                    if any(b < 0 or b > 0xffffffff for b in raw):
                        p.append('%s.pattern_hex: words must be 32-bit' % where)
                    if len(raw) * 4 < 4:
                        p.append('%s.pattern_hex: at least one word' % where)
        if a.get('pattern_bytes') is not None and (not isinstance(a['pattern_bytes'], int) or a['pattern_bytes'] <= 0):
            p.append('%s.pattern_bytes: expected a positive int' % where)
        if a.get('source') is not None and not _SOURCE_RE.match(str(a.get('source'))):
            p.append('%s.source: expected path:line' % where)

    audit = d.get('audit')
    if audit is not None:
        if not isinstance(audit, dict):
            p.append('audit: expected an object')
        else:
            roots = audit.get('roots')
            if not isinstance(roots, list) or not roots or not all(isinstance(x, str) and x for x in roots):
                p.append('audit.roots: expected a non-empty list of strings')
            for field in ('version_patterns',):
                vals = audit.get(field)
                if not isinstance(vals, list) or not vals:
                    p.append('audit.%s: expected a non-empty list' % field)
                    continue
                for i, rx in enumerate(vals):
                    try:
                        re.compile(rx)
                    except re.error as e:
                        p.append('audit.%s[%d]: %s' % (field, i, e))
            try:
                re.compile(audit.get('offset_pattern', ''))
            except re.error as e:
                p.append('audit.offset_pattern: %s' % e)
    return p


# ---------------------------------------------------------------------------------------------
# Convenience accessors


def runtime_values(key: str | None = None, path: str | Path | None = None) -> dict:
    """Flat values an existing caller needs, with the same names the legacy pins used."""
    d = load_descriptor(key, path)
    rt = d['runtime']
    sdk = rt.get('sdk', {})
    return {
        'key': d['key'],
        'label': d['label'],
        'platform': rt['platform'],
        'version': rt['version'],
        'build': rt['build'],
        'arch': rt['arch'],
        'mach_o_cpu': rt['mach_o_cpu'],
        'cache_key': rt['cache_key'],
        'volume_runtime_root': rt['volume_runtime_root'],
        'runtime_bytes': rt['runtime_bytes'],
        'manifest_path': rt['manifest']['path'],
        'manifest_sha256': rt['manifest']['sha256'],
        'manifest_prefix': rt['manifest']['prefix'],
        'archive_sha256': rt['archive']['sha256'],
        'archive_bytes': rt['archive']['bytes'],
        'sdk_version': sdk.get('version', ''),
        'sdk_build': sdk.get('build', ''),
        'link_min_version': sdk.get('link_min_version', ''),
        'link_sdk_version': sdk.get('link_sdk_version', ''),
        'fallback': bool(d.get('fallback')),
    }


def link_flags(key: str | None = None) -> list[str]:
    """The ``-arch``/``-platform_version`` pair every host link command must use."""
    v = runtime_values(key)
    return ['-arch', v['arch'], '-platform_version', 'ios-simulator',
            v['link_min_version'], v['link_sdk_version']]


def patch_anchors(key: str | None = None) -> list[dict]:
    return list(load_descriptor(key).get('patch_anchors', []))


def daemons(key: str | None = None) -> dict:
    return dict(load_descriptor(key).get('daemons', {}))


def matches_receipt(receipt: dict, key: str | None = None) -> bool:
    """True when a sealed runtime receipt records this descriptor's version and build."""
    v = runtime_values(key)
    return (receipt.get('runtime_version') == v['version']
            and receipt.get('runtime_build') == v['build'])


# ---------------------------------------------------------------------------------------------
# Diagnostic CLI


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description='Load and validate a Frostline runtime descriptor.')
    sub = ap.add_subparsers(dest='cmd', required=True)
    show = sub.add_parser('show', help='print the descriptor or its flat values')
    show.add_argument('--key', default=DEFAULT_KEY)
    show.add_argument('--path')
    show.add_argument('--flat', action='store_true', help='print runtime_values() instead of the document')
    sub.add_parser('keys', help='list descriptor keys on disk')
    val = sub.add_parser('validate', help='validate a descriptor file')
    val.add_argument('--path')
    val.add_argument('--key', default=DEFAULT_KEY)
    args = ap.parse_args(argv)
    try:
        if args.cmd == 'keys':
            print('\n'.join(available_keys()))
            return 0
        if args.cmd == 'show':
            d = load_descriptor(args.key, args.path)
            print(json.dumps(runtime_values(args.key, args.path) if args.flat else d,
                             indent=2, sort_keys=False))
            return 0
        if args.cmd == 'validate':
            d = load_descriptor(args.key, args.path)
            problems = validate_descriptor(d)
            if problems:
                for x in problems:
                    print('INVALID: ' + x)
                return 1
            print('OK %s (%s)' % (d['key'], 'fallback' if d.get('fallback') else 'descriptor'))
            return 0
    except DescriptorError as e:
        print('runtime_descriptor: %s' % e, file=sys.stderr)
        return 2
    return 2


if __name__ == '__main__':
    sys.exit(main())