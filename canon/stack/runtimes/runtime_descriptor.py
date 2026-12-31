#!/usr/bin/env python3
"""Runtime descriptor loader and validator for Frostline's iOS simulator runtime.

The canonical source of a runtime's identity is one JSON file per runtime under this folder
(``canon/stack/runtimes/<key>.json``).  This module is the only thing callers should import:
it validates the descriptor and exposes the version, build, SDK, path and anchor values.

Setup rows
----------
``canon/stack/tools/frostline_setup.BUILDS`` is generated from these files (:func:`setup_rows`); there is no
hand-written row any more, so the descriptor cannot drift from setup.  A checkout or kit without this folder is
broken and says so (:class:`DescriptorError`); the old fallback to ``BUILDS`` is gone because ``BUILDS`` now comes
from here.  Schema 2 adds ``default``, ``status``, ``pins`` (base layer and additions pins per runtime build) and
``capabilities`` (named behavioural differences, class (c) of the census).

No Apple bytes: the descriptor stores identifiers, hashes, relative paths and measured offsets
only.

CLI (diagnostic)::

    python3 canon/stack/runtimes/runtime_descriptor.py show
    python3 canon/stack/runtimes/runtime_descriptor.py show --key ios-26.5-23F77-arm64
    python3 canon/stack/runtimes/runtime_descriptor.py validate [--path FILE]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

DESCRIPTOR_DIR = Path(__file__).resolve().parent
REPO = DESCRIPTOR_DIR.parents[2]          # canon/stack/runtimes -> repo root
SCHEMA_VERSION = 2
SUPPORTED_SCHEMAS = (1, 2)
# The setup cache directory carries the arch suffix; the descriptor is named for the runtime
# identity only.  Both spellings load the same document.
KIND = 'frostline-runtime-descriptor'

ALLOWED_ARCHES = frozenset({'arm64', 'arm64e', 'x86_64', 'armv7', 'armv7s'})
ALLOWED_ANCHOR_KINDS = frozenset({
    'uuid_symbol_pattern', 'uuid_sha256_pattern', 'image_sha256_symbol_pattern',
    'symbol_pattern', 'symbol_offset', 'image_offset', 'objc_method_offset',
})
ALLOWED_DYLD_MODES = frozenset({'optional', 'required', 'disabled'})
# complete: offered and may be the default; opt-in: set up, derived and prewarmed only on request (--key), never the
# default; partial: set up on request as data only (no derive, no launch)
ALLOWED_STATUS = frozenset({'complete', 'opt-in', 'partial'})
FONT_RELATIVE = 'System/Library/Fonts/Core/SFUI.ttf'   # the one file the resource view is asked for by name
ALLOWED_PROBES = frozenset({'objc_class', 'objc_selector', 'feature_flag', 'plist_value', 'file', 'symbol', 'manual'})
_CAP_RE = re.compile(r'^[a-z][a-z0-9_]*$')

_VERSION_RE = re.compile(r'^\d+(?:\.\d+)*$')
_BUILD_RE = re.compile(r'^[0-9][0-9A-Za-z]*$')
_MODEL_RE = re.compile(r'^iP(hone|ad)[0-9]+,[0-9]+$')
_KEY_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')
_HEX64_RE = re.compile(r'^[0-9a-f]{64}$')
_SOURCE_RE = re.compile(r'^[^:\n]+:\d+$')


class DescriptorError(Exception):
    """A descriptor cannot be loaded or is structurally invalid."""


# ---------------------------------------------------------------------------------------------
# Loading


DESCRIPTOR_GLOB = 'ios-*.json'    # the one file-name rule: the loader, the kit builder and the export whitelist use it


def _stems() -> list[Path]:
    return sorted(DESCRIPTOR_DIR.glob(DESCRIPTOR_GLOB))


def _no_repeats(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise DescriptorError('repeated JSON field %r' % k)
        out[k] = v
    return out


def _reject_json_constant(value: str):
    raise DescriptorError('invalid JSON constant %s' % value)


def _read_json(path: Path) -> dict:
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f, object_pairs_hook=_no_repeats, parse_constant=_reject_json_constant)
    except OSError as e:
        raise DescriptorError('cannot read %s: %s' % (path, e)) from e
    except DescriptorError as e:
        raise DescriptorError('%s: %s' % (path, e)) from e
    except (ValueError, RecursionError) as e:
        raise DescriptorError('%s is not JSON: %s' % (path, e)) from e
    if not isinstance(data, dict):
        raise DescriptorError('%s is not a JSON object' % path)
    return data


_CATALOG: dict = {}


def catalog() -> dict:
    """The whole descriptor folder, checked as one unit; raises :class:`DescriptorError` naming the file and field.

    Fails closed (review of #1255, R1): every file must parse without repeated fields, validate under schema 2, carry
    its own file name as ``key``; exactly one descriptor is ``default`` and it is ``complete``; setup keys, runtime
    builds and full-manifest digests are unique, so no row can replace another build's pins. Cached per
    folder state (names, sizes, mtimes)."""
    stems = _stems()
    try:
        state = (str(DESCRIPTOR_DIR), tuple((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in stems))
    except OSError as e:
        raise DescriptorError('cannot read the runtime descriptors in %s: %s' % (DESCRIPTOR_DIR, e)) from e
    if _CATALOG.get('state') == state:
        return _CATALOG['value']
    docs, problems = {}, []
    for p in stems:
        try:
            d = _read_json(p)
        except DescriptorError as e:
            problems.append(str(e))
            continue
        bad = validate_descriptor(d)
        if d.get('schema_version') != SCHEMA_VERSION:
            bad.append('schema_version: production catalogs take schema %d only, got %r' % (SCHEMA_VERSION, d.get('schema_version')))
        if not bad and d.get('key') != p.stem:
            bad.append('key: %r differs from the file name %r' % (d.get('key'), p.stem))
        if bad:
            problems.append('%s: %s' % (p, '; '.join(bad)))
            continue
        docs[p.stem] = d
    if not problems:
        defaults = [k for k, d in docs.items() if d.get('default') is True]
        if len(defaults) != 1:
            problems.append('%s: expected exactly one descriptor with "default": true, found %s'
                            % (DESCRIPTOR_DIR, ', '.join(defaults) or 'none'))
        elif docs[defaults[0]].get('status') != 'complete':
            problems.append('%s: the default runtime must be status complete' % descriptor_path(defaults[0]))
        for what, get in (('setup key', lambda d: d['runtime']['cache_key']),
                          ('runtime build', lambda d: d['runtime']['build']),
                          ('full manifest digest', lambda d: d['runtime']['manifest']['sha256'])):
            seen = {}
            for k, d in docs.items():
                v = get(d)
                if v in seen:
                    problems.append('%s and %s share the %s %s' % (seen[v], k, what, v))
                seen[v] = k
        for k, d in docs.items():
            alias = d['runtime']['cache_key']
            if alias != k and alias in docs:
                problems.append('%s: runtime.cache_key %r shadows another descriptor key (setup key collision)' % (k, alias))
    if problems:
        raise DescriptorError('runtime descriptor catalog %s is not usable: %s' % (DESCRIPTOR_DIR, ' | '.join(problems)))
    value = {'docs': docs, 'default': defaults[0],
             'aliases': {d['runtime']['cache_key']: k for k, d in docs.items() if d['runtime']['cache_key'] != k}}
    _CATALOG.update(state=state, value=value)
    return value


def _default_key() -> str:
    try:
        return catalog()['default']
    except DescriptorError:
        return ''          # every catalog call raises the error itself; importing the module stays possible


def canonical_key(key: str | None = None) -> str:
    key = key or catalog()['default']
    return catalog()['aliases'].get(key, key)


def descriptor_path(key: str | None = None) -> Path:
    """Path of the descriptor for *key* (it need not exist)."""
    key = key or DEFAULT_KEY
    if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
        raise DescriptorError('invalid runtime descriptor key')
    return DESCRIPTOR_DIR / (key + '.json')


def available_keys() -> list[str]:
    """Descriptor file stems on disk, sorted; excludes the drift baseline (no validation: see catalog())."""
    return [p.stem for p in _stems()]


def load_descriptor(key: str | None = None, path: str | Path | None = None) -> dict:
    """A descriptor of the checked catalog (``key`` defaults to the catalog's default; a setup key is an alias).

    An explicit ``path`` loads and validates that one file alone (tools and tests that build descriptors)."""
    if path is not None:
        p = Path(path)
        if not p.is_absolute():
            p = REPO / p
        data = _read_json(p)
        problems = validate_descriptor(data)
        if problems:
            raise DescriptorError('%s: %s' % (p, '; '.join(problems)))
        return data
    cat = catalog()
    k = canonical_key(key)
    if k not in cat['docs']:
        raise DescriptorError('no runtime descriptor %r in %s (known: %s)' % (k, DESCRIPTOR_DIR, ', '.join(cat['docs']) or 'none'))
    return cat['docs'][k]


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
    if type(d.get('schema_version')) is not int or d['schema_version'] not in SUPPORTED_SCHEMAS:
        p.append('schema_version: expected one of %s, got %r' % (list(SUPPORTED_SCHEMAS), d.get('schema_version')))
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
    if not isinstance(rt.get('arch'), str) or rt.get('arch') not in ALLOWED_ARCHES:
        p.append('runtime.arch: expected one of %s, got %r' % (sorted(ALLOWED_ARCHES), rt.get('arch')))
    if rt.get('platform') not in ('iOS', 'tvOS', 'watchOS', 'visionOS'):
        p.append('runtime.platform: unexpected %r' % (rt.get('platform'),))
    if type(rt.get('mach_o_cpu')) is not int:
        p.append('runtime.mach_o_cpu: expected int, got %r' % (rt.get('mach_o_cpu'),))
    for field in ('volume_runtime_root', 'cache_key'):
        _need(p, 'runtime.' + field, rt.get(field))
    if rt.get('cache_key') and not _KEY_RE.fullmatch(str(rt['cache_key'])):   # it names folders setup writes
        p.append('runtime.cache_key: %r is not a plain name (letters, digits, . _ -; no leading dot)' % (rt['cache_key'],))
    if 'phones' in rt:   # Apple's own profile of the runtime: the phones it is made for, or those it refuses
        named = rt['phones']
        lists = [v for v in named.values() if v] if isinstance(named, dict) and named and set(named) <= {'only', 'not', 'source'} else []
        if not isinstance(named, dict) or not isinstance(named.get('source'), str) or len(lists) != 2 or not all(
                isinstance(x, str) and _MODEL_RE.match(x) for v in lists if isinstance(v, list) for x in v):
            p.append('runtime.phones: expected {source, and only or not: ["iPhone19,4", ...]}, got %r' % (named,))
    route = download_route(d)
    if route is None:
        p.append('runtime: the download facts (%s) are all present (the download kit) or all absent (the import-only kit)'
                 % ', '.join(DOWNLOAD_FIELDS))
    if route:
        for field in ('dvt_identifier', 'asset_type', 'asset_audience'):
            _need(p, 'runtime.' + field, rt.get(field), nonempty=False)
    if isinstance(rt.get('volume_runtime_root'), str) and rt['volume_runtime_root'].startswith('/'):
        p.append('runtime.volume_runtime_root: must be relative (no leading /)')
    if type(rt.get('runtime_bytes')) is not int or rt.get('runtime_bytes', 0) < 0:
        p.append('runtime.runtime_bytes: expected a non-negative int')

    manifest = rt.get('manifest')
    if not isinstance(manifest, dict):
        p.append('runtime.manifest: expected an object')
    else:
        if route:
            _need(p, 'runtime.manifest.path', manifest.get('path'))
        if not _is_hex64(manifest.get('sha256', '')):
            p.append('runtime.manifest.sha256: expected 64 lowercase hex chars')
        if not isinstance(manifest.get('prefix'), str) or not manifest.get('prefix', '').endswith('/'):
            p.append('runtime.manifest.prefix: must end with /')

    archive = rt.get('archive')
    if not route:
        pass
    elif not isinstance(archive, dict):
        p.append('runtime.archive: expected an object')
    else:
        if type(archive.get('bytes')) is not int or archive.get('bytes', 0) <= 0:
            p.append('runtime.archive.bytes: expected a positive int')
        if not _is_hex64(archive.get('sha256', '')):
            p.append('runtime.archive.sha256: expected 64 lowercase hex chars')
        _need(p, 'runtime.archive.dmg_member', archive.get('dmg_member'), nonempty=False)

    apfs = rt.get('apfs_layout')
    if not route or (apfs is None and d.get('schema_version') == 2):
        pass                                  # schema 2: a runtime without a structural map installs by the DMG route
    elif not isinstance(apfs, dict):
        p.append('runtime.apfs_layout: expected an object')
    else:
        _need(p, 'runtime.apfs_layout.path', apfs.get('path'), nonempty=False)
        if not _is_hex64(apfs.get('sha256', '')):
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
        if not isinstance(dyld.get('mode'), str) or dyld.get('mode') not in ALLOWED_DYLD_MODES:
            p.append('dyld_cache.mode: expected one of %s, got %r' % (sorted(ALLOWED_DYLD_MODES), dyld.get('mode')))
        _need(p, 'dyld_cache.root_relative', dyld.get('root_relative'))
        _need(p, 'dyld_cache.builder', dyld.get('builder'))
        for field in ('order_files', 'suffixes'):
            v = dyld.get(field)
            if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
                p.append('dyld_cache.%s: expected a list of non-empty strings' % field)
        if dyld.get('mode') == 'required':   # the runtime's own cache: a launch maps this one and no other
            _need(p, 'dyld_cache.cache_stem', dyld.get('cache_stem'))
            if not isinstance(dyld.get('uuid'), str) or not re.fullmatch(r'[0-9a-f]{32}', dyld['uuid']):
                p.append('dyld_cache.uuid: expected 32 lowercase hex chars (a runtime that brings its own cache pins it)')
            images = dyld.get('images')
            if not isinstance(images, dict) or not images or not all(
                    isinstance(k, str) and k.startswith('/') and isinstance(v, str) and re.fullmatch(r'[0-9a-f]{32}', v) for k, v in images.items()):
                p.append('dyld_cache.images: expected {install path: UUID} of the libraries a launch identifies in the cache')
        else:
            p.extend('dyld_cache.%s: only a runtime that brings its own cache pins one (mode required)' % f for f in ('uuid', 'images') if f in dyld)
        caps = d.get('capabilities') if isinstance(d.get('capabilities'), dict) else {}
        cached_only = caps.get('libdyld_in_prebuilt_cache_only')
        cached_only = bool(cached_only.get('value')) if isinstance(cached_only, dict) else False
        if cached_only != (dyld.get('mode') == 'required'):
            p.append('dyld_cache.mode: %r, but capabilities.libdyld_in_prebuilt_cache_only is %s: a runtime whose libraries exist '
                     'only in its own cache cannot start without it, and only such a runtime requires one'
                     % (dyld.get('mode'), str(cached_only).lower()))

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
            if isinstance(svc, str):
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
        else:
            ids.add(aid)
        _need(p, where + '.library', a.get('library'))
        _need(p, where + '.symbol', a.get('symbol'))
        if a.get('symbol_mangled') is not None:
            _need(p, where + '.symbol_mangled', a.get('symbol_mangled'))
        kind = a.get('kind')
        if not isinstance(kind, str) or kind not in ALLOWED_ANCHOR_KINDS:
            p.append('%s.kind: expected one of %s, got %r' % (where, sorted(ALLOWED_ANCHOR_KINDS), kind))
        if a.get('uuid') is not None and not re.match(r'^[0-9a-f]{32}$', str(a.get('uuid'))):
            p.append('%s.uuid: expected 32 lowercase hex chars' % where)
        for field in ('image_sha256', 'pattern_sha256'):
            if a.get(field) is not None and not _is_hex64(a.get(field)):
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
            elif type(hint) is int and hint != int(hint_hex, 16):
                p.append('%s.offset_hint (%d) disagrees with offset_hint_hex (%s)'
                         % (where, hint, hint_hex))
        c = a.get('c')
        if c is not None:
            if not isinstance(c, dict) or set(c) - {'file', 'name', 'const'}:
                p.append('%s.c: expected {file, name, const?}' % where)
            else:
                f = c.get('file')
                if not isinstance(f, str) or not re.match(r'^runtime/[A-Za-z0-9_./-]+\.(c|m|h|mm)$', f) or '..' in f:
                    p.append('%s.c.file: expected a runtime/ C source path' % where)
                if not isinstance(c.get('name'), str) or not re.match(r'^[a-z_][a-z0-9_]*$', c['name']):
                    p.append('%s.c.name: expected a lowercase C identifier' % where)
                if 'const' in c and not isinstance(c['const'], bool):
                    p.append('%s.c.const: expected a bool' % where)
            if a.get('uuid') is None or hint is None:
                p.append('%s.c: a C anchor needs uuid and offset_hint (its row is keyed by LC_UUID)' % where)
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
        if a.get('pattern_bytes') is not None and (type(a['pattern_bytes']) is not int or a['pattern_bytes'] <= 0):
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
                    except (re.error, TypeError) as e:
                        p.append('audit.%s[%d]: %s' % (field, i, e))
            try:
                re.compile(audit.get('offset_pattern', ''))
            except (re.error, TypeError) as e:
                p.append('audit.offset_pattern: %s' % e)
    if d.get('schema_version') == 2:
        p.extend(_validate_v2(d, rt))
    return p


# What only the download route needs: where Apple serves the runtime and the Apple-derived file manifest. An import-only kit
# (canon/stack/kit/kit_variant.py) carries none of them; a descriptor with some but not all is refused.
DOWNLOAD_FIELDS = ('dvt_identifier', 'asset_type', 'asset_audience', 'archive', 'apfs_layout', 'manifest.path')


def _has(rt: dict, field: str) -> bool:
    head, _, tail = field.partition('.')
    return head in rt and (not tail or (isinstance(rt[head], dict) and tail in rt[head]))


def download_route(d: dict) -> bool | None:
    """True: the descriptor carries the download facts; False: none (import only); None: some (refused). A schema 2
    descriptor may lack apfs_layout on the download route (it installs by the DMG route)."""
    rt = d.get('runtime') or {}
    have = {f for f in DOWNLOAD_FIELDS if _has(rt, f)}
    if not have:
        return False
    optional = {'apfs_layout'} if d.get('schema_version') == 2 else set()
    return True if set(DOWNLOAD_FIELDS) - optional <= have else None


def strip_download(d: dict) -> dict:
    """The import-only form of a descriptor: the same document without DOWNLOAD_FIELDS."""
    out = json.loads(json.dumps(d))
    rt = out['runtime']
    for f in DOWNLOAD_FIELDS:
        head, _, tail = f.partition('.')
        if tail:
            rt.get(head, {}).pop(tail, None)
        else:
            rt.pop(head, None)
    return out


def _is_hex64(v) -> bool:
    return isinstance(v, str) and bool(_HEX64_RE.fullmatch(v))


def _validate_v2(d: dict, rt: dict) -> list[str]:
    """Schema 2 sections: default, status, pins, capabilities."""
    p: list[str] = []
    if 'default' in d and not isinstance(d['default'], bool):
        p.append('default: expected true or false')
    if not isinstance(d.get('status'), str) or d.get('status') not in ALLOWED_STATUS:
        p.append('status: expected one of %s, got %r' % (sorted(ALLOWED_STATUS), d.get('status')))
    if d.get('status') == 'complete' and not d.get('patch_anchors'):
        p.append('status: a complete descriptor carries its patch anchors (use "partial" until they are scanned)')
    if d.get('status') == 'opt-in' and d.get('default'):
        p.append('status: an opt-in runtime is never the default')

    pins = d.get('pins')
    if not isinstance(pins, dict):
        p.append('pins: expected an object')
        pins = {}
    bl = pins.get('base_layer')
    if not isinstance(bl, dict):
        p.append('pins.base_layer: expected an object')
    else:
        if not _is_hex64(bl.get('full_manifest_sha256', '')):
            p.append('pins.base_layer.full_manifest_sha256: expected 64 lowercase hex chars')
        elif isinstance(rt.get('manifest'), dict) and bl['full_manifest_sha256'] != rt['manifest'].get('sha256'):
            p.append('pins.base_layer.full_manifest_sha256: differs from runtime.manifest.sha256 (one manifest per runtime)')
    archive = rt.get('archive') if isinstance(rt.get('archive'), dict) else {}
    dmg = archive.get('dmg_bytes')
    if download_route(d) and (not isinstance(dmg, int) or isinstance(dmg, bool) or dmg <= 0):
        p.append('runtime.archive.dmg_bytes: expected a positive int')
    complete = d.get('status') == 'complete'
    if isinstance(bl, dict):
        # the runtime's fingerprint: base_layer's canonical inventory digest. An import with no manifest is checked by it alone.
        for f in ('inventory_sha256',):
            if bl.get(f) is not None and not _is_hex64(bl[f]):
                p.append('pins.base_layer.%s: expected 64 lowercase hex chars or null' % f)
            elif bl.get(f) is None and d.get('status') in ('complete', 'opt-in'):
                p.append('pins.base_layer.%s: a %s runtime pins it (derive checks its layer by it)' % (f, d['status']))
    rtools = pins.get('runtime_tools')
    if rtools is not None and (not isinstance(rtools, dict) or not _is_hex64(rtools.get('sha256', ''))):
        p.append('pins.runtime_tools.sha256: expected 64 lowercase hex chars (tools_digest of the three runtime tools)')
    add = pins.get('additions')
    if add is None and complete:
        p.append('pins.additions: a complete runtime carries its additions pins')
    if add is not None:
        if not isinstance(add, dict):
            p.append('pins.additions: expected an object or null')
        else:
            for f in ('source_full_receipt_sha256', 'trampolines_receipt_sha256'):
                if f not in add or (add[f] is not None and not _is_hex64(add[f])):
                    p.append('pins.additions.%s: expected 64 lowercase hex chars or null' % f)
                elif complete and add.get(f) is None:
                    p.append('pins.additions.%s: a complete runtime pins it (null is for partial runtimes only)' % f)
            manifest = rt.get('manifest')
            if isinstance(manifest, dict) and add.get('source_full_manifest_sha256') != manifest.get('sha256'):
                p.append('pins.additions.source_full_manifest_sha256: differs from runtime.manifest.sha256')
            tr = add.get('trampolines')
            if not isinstance(tr, dict):
                p.append('pins.additions.trampolines: expected an object')
            else:
                if not isinstance(tr.get('relative'), str) or not tr.get('relative') or tr['relative'].startswith('/'):
                    p.append('pins.additions.trampolines.relative: expected a relative path')
                if not _is_hex64(tr.get('sha256', '')):
                    p.append('pins.additions.trampolines.sha256: expected 64 lowercase hex chars')
                if not isinstance(tr.get('size'), int) or isinstance(tr.get('size'), bool) or tr['size'] <= 0:
                    p.append('pins.additions.trampolines.size: expected a positive int')

    font = pins.get('font')
    if font is not None and not (isinstance(font, dict) and add is not None and font.get('relative') == FONT_RELATIVE
                                 and _is_hex64(font.get('sha256', '')) and type(font.get('size')) is int and font['size'] > 0):
        p.append('pins.font: expected {relative: %s, sha256, size} beside pins.additions, or no field' % FONT_RELATIVE)

    held = pins.get('files_in_view', [])
    if not (isinstance(held, list) and (add is not None or not held) and all(
            isinstance(f, dict) and set(f) == {'relative', 'sha256', 'size'} and isinstance(f['relative'], str) and f['relative'].startswith('System/Library/')
            and '..' not in f['relative'].split('/') and _is_hex64(f['sha256']) and type(f['size']) is int and f['size'] > 0 for f in held)):
        p.append('pins.files_in_view: expected a list of {relative: System/Library/..., sha256, size} beside pins.additions, or no field')

    caps = d.get('capabilities')
    if not isinstance(caps, dict):
        p.append('capabilities: expected an object')
        caps = {}
    for name, c in caps.items():
        where = 'capabilities.%s' % name
        if not _CAP_RE.match(name):
            p.append(where + ': name must be lower_snake_case')
        if not isinstance(c, dict):
            p.append(where + ': expected an object')
            continue
        if not isinstance(c.get('value'), bool):
            p.append(where + '.value: expected true or false')
        if not isinstance(c.get('evidence'), str) or not re.match(r'^(MEASURED|INFERRED|SCANNED)\b', c.get('evidence', '')):
            p.append(where + '.evidence: must start with MEASURED, INFERRED or SCANNED')
        probe = c.get('probe')
        if not isinstance(probe, dict) or not isinstance(probe.get('kind'), str) or probe.get('kind') not in ALLOWED_PROBES:
            p.append(where + '.probe.kind: expected one of %s' % sorted(ALLOWED_PROBES))
        elif probe['kind'] != 'manual' and not isinstance(probe.get('match'), str):
            p.append(where + '.probe.match: expected a string (what the scanner looks for)')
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
        'manifest_path': rt['manifest'].get('path'),
        'manifest_sha256': rt['manifest']['sha256'],
        'manifest_prefix': rt['manifest']['prefix'],
        'archive_sha256': (rt.get('archive') or {}).get('sha256'),
        'archive_bytes': (rt.get('archive') or {}).get('bytes'),
        'sdk_version': sdk.get('version', ''),
        'sdk_build': sdk.get('build', ''),
        'link_min_version': sdk.get('link_min_version', ''),
        'link_sdk_version': sdk.get('link_sdk_version', ''),
        'fallback': bool(d.get('fallback')),
    }


def patch_anchors(key: str | None = None) -> list[dict]:
    return list(load_descriptor(key).get('patch_anchors', []))


def capabilities(key: str | None = None) -> dict[str, bool]:
    """Named behavioural differences of a runtime (census class (c)); absent names are False."""
    return {k: bool(v.get('value')) for k, v in (load_descriptor(key).get('capabilities') or {}).items()}


# ---------------------------------------------------------------------------------------------
# Setup rows and pins (the values frostline_setup and runtime/ui-runtime-inputs used to hard-code)


def setup_row(d: dict) -> dict:
    """The legacy ``frostline_setup.BUILDS`` row of one descriptor, field for field (same names, same values)."""
    rt = d['runtime']
    pins = d.get('pins') or {}
    row = {
        'platform': rt['platform'], 'version': rt['version'], 'build': rt['build'], 'arch': rt['arch'],
        'download': bool(download_route(d)),
        'volume_runtime_root': rt['volume_runtime_root'],
        'manifest_sha256': rt['manifest']['sha256'],
        'manifest_prefix': rt['manifest']['prefix'],
        'inventory_sha256': (pins.get('base_layer') or {}).get('inventory_sha256'),
        'runtime_tools_sha256': (pins.get('runtime_tools') or {}).get('sha256'),
        'runtime_bytes': rt['runtime_bytes'],
        'mach_o_cpu': rt['mach_o_cpu'],
    }
    if own := own_cache(d):   # its libraries are no files: setup looks for them in this cache
        row['own_cache'] = own
    if runtime_name(d) != rt['version']:   # two runtimes of one version: this one's word for --runtime
        row['name'] = runtime_name(d)
    if only := (rt.get('phones') or {}).get('only'):   # Apple made it for these phones alone: setup's own first start takes one of them
        row['phones'] = list(only)
    if not row['download']:   # the import-only kit: the user brings the runtime; nothing names where Apple serves it
        return row
    row.update({
        'dvt_identifier': rt['dvt_identifier'],
        'asset_type': rt['asset_type'],
        'asset_audience': rt['asset_audience'],
        'archive_bytes': rt['archive']['bytes'],
        'archive_sha256': rt['archive']['sha256'],
        'dmg_member': rt['archive']['dmg_member'],
        'dmg_bytes': rt['archive']['dmg_bytes'],
        'manifest': rt['manifest']['path'],
    })
    apfs = rt.get('apfs_layout')
    if apfs:
        row['apfs_layout'] = apfs['path']
        row['apfs_layout_sha256'] = apfs['sha256']
    return row


def runtime_name(d: dict) -> str:
    """The word that ``--runtime`` takes for this runtime: its version, or, for an iOS that Apple made for one phone alone, the version with
    that phone's word (``27.2-duo``), as its key has it. Runtime.Name in canon/go/domain/lifecycle/runtime.go reads it the same way."""
    rt = d['runtime']
    return d['key'].removesuffix('-' + rt['build']).removeprefix('ios-') if rt['platform'] == 'iOS' else rt['version']


def own_cache(d: dict) -> dict | None:
    """The library cache this runtime brings itself, or None. Its libraries exist nowhere else (``dyld_cache.mode`` required), so every
    process of a launch maps this cache, and a launch without it is refused. ``directory`` is below RuntimeRoot; ``uuid`` is the one
    in the header of ``directory/stem``; ``images`` names the libraries a launch identifies in it, by their UUIDs."""
    dyld = d['dyld_cache']
    if dyld['mode'] != 'required':
        return None
    return {'directory': dyld['root_relative'], 'stem': dyld['cache_stem'], 'uuid': dyld['uuid'], 'images': dict(dyld['images'])}


def layer_path(d: dict) -> str:
    """Where the sealed runtime lies below cache/runtimes: in the folder of its setup key, or, when its libraries exist only in Apple's
    prebuilt cache, in KEY.simruntime/Contents/Resources as on a Mac. Such a runtime's dyld looks a program up in the cache for a
    path only when it holds the words "simruntime/Contents/Resources/RuntimeRoot". Without them NSBundle finds no program of the
    bundles that are a folder with an Info.plist: 69 accessibility bundles of iOS 27.2, and no SwiftUI app can be read or tapped."""
    key = d['runtime']['cache_key']
    return key + '.simruntime/Contents/Resources' if own_cache(d) else key


def layer_paths() -> dict[str, str]:
    """``{setup key: layer_path}`` for every descriptor."""
    return {d['runtime']['cache_key']: layer_path(d) for d in all_descriptors()}


def all_descriptors() -> list[dict]:
    """Every descriptor of the checked catalog (a broken catalog raises: setup must not silently lose or swap a runtime)."""
    return list(catalog()['docs'].values())


def setup_rows() -> dict[str, dict]:
    """``{setup key: legacy row}`` for every descriptor, default first (``frostline_setup.BUILDS``)."""
    default = catalog()['default']
    ds = sorted(all_descriptors(), key=lambda d: (d['key'] != default, d['key']))
    rows = {}
    for d in ds:
        k = d['runtime']['cache_key']
        if k in rows:
            raise DescriptorError('two runtime descriptors share the setup key %s' % k)
        rows[k] = setup_row(d)
    return rows


def statuses() -> dict[str, str]:
    """``{setup key: status}``: complete, opt-in or partial (setup's OFFERED and data-only rules read it)."""
    return {d['runtime']['cache_key']: d['status'] for d in all_descriptors()}


def default_setup_key() -> str:
    """The default runtime's setup key (``ios-26.5-23F77-arm64`` today)."""
    return load_descriptor()['runtime']['cache_key']


def base_layer_manifests() -> dict[str, tuple[str, str]]:
    """runtime build -> (runtime version, decompressed full-manifest sha256): what base_layer.py seals and verifies."""
    out = {}
    for d in all_descriptors():
        bl = (d.get('pins') or {}).get('base_layer')
        if bl:
            out[d['runtime']['build']] = (d['runtime']['version'], bl['full_manifest_sha256'])
    return out


def base_layer_inventories() -> dict[str, tuple[str, str, str]]:
    """runtime fingerprint (pins.base_layer.inventory_sha256) -> (build, version, full-manifest sha256): an import sealed
    without a manifest is identified by its inventory digest alone."""
    out = {}
    for d in all_descriptors():
        bl = (d.get('pins') or {}).get('base_layer') or {}
        if bl.get('inventory_sha256'):
            out[bl['inventory_sha256']] = (d['runtime']['build'], d['runtime']['version'], bl['full_manifest_sha256'])
    return out


def own_caches() -> dict[str, dict]:
    """runtime build -> own_cache() of the runtimes that bring one (the default runtime does not)."""
    return {d['runtime']['build']: row for d in all_descriptors() if (row := own_cache(d))}


def additions_pins() -> dict[str, dict]:
    """runtime build -> additions.py pins (receipt chain + the libobjc trampolines file); null fields: no such record."""
    out = {}
    for d in all_descriptors():
        add = (d.get('pins') or {}).get('additions')
        if add:
            tr = add['trampolines']
            out[d['runtime']['build']] = {
                'runtime_version': d['runtime']['version'],
                'source_full_receipt_sha256': add['source_full_receipt_sha256'],
                'source_full_manifest_sha256': add['source_full_manifest_sha256'],
                'trampolines_receipt_sha256': add['trampolines_receipt_sha256'],
                'relative': tr['relative'], 'sha256': tr['sha256'], 'size': tr['size'],
            }
            if d['pins'].get('font'):
                out[d['runtime']['build']]['font'] = d['pins']['font']   # a runtime that brings its own (README, "pins.font")
            if d['pins'].get('files_in_view'):
                out[d['runtime']['build']]['files_in_view'] = d['pins']['files_in_view']
    return out


def pins_digest(table) -> str:
    """sha256 of a pin table's canonical JSON: modules that read pins from here add it to their module identity, so a
    cached verdict keyed by the module's file hash does not outlive a change of the data it checked against."""
    import hashlib
    return hashlib.sha256(json.dumps(table, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def check_catalog(setup_dir=None) -> dict:
    """The kit builder's gate (#1255 review R3/R4): the catalog is usable, and every complete runtime's full manifest is
    staged under ``setup_dir`` or its fingerprint is pinned (a kit with no manifest checks the download by it); a partial
    runtime may have neither (setup then reports it unavailable before any fetch). Returns {'files', 'unstaged_partial'}."""
    cat = catalog()
    unstaged = []
    for k, d in cat['docs'].items():
        if setup_dir is not None and download_route(d) and not (Path(setup_dir) / d['runtime']['manifest']['path']).is_file() \
                and not ((d.get('pins') or {}).get('base_layer') or {}).get('inventory_sha256'):
            if d.get('status') != 'partial':
                raise DescriptorError('%s: %s runtime with neither its staged manifest %s nor a pinned fingerprint'
                                      % (k, d['status'], d['runtime']['manifest']['path']))
            unstaged.append(k)
    return {'files': [p.name for p in _stems()] + ['runtime_descriptor.py'], 'unstaged_partial': unstaged}


# ---------------------------------------------------------------------------------------------
# Diagnostic CLI


def main(argv: list[str] | None = None) -> int:
    import argparse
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


# the catalog's default key at import ('' when the catalog is unusable: every catalog call then raises the reason)
DEFAULT_KEY = _default_key()


if __name__ == '__main__':
    sys.exit(main())
