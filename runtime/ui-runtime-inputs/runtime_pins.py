"""Runtime pins for the ui-runtime-inputs modules, read from the runtime descriptors (iOS-version-as-data).

base_layer.py, additions.py, resource_view.py and textinputui.py used to hold the iOS 26.5 (23F77) values as
constants. They now read one table per runtime build from the descriptors (canon/stack/runtimes/<key>.json), so a
new runtime is a descriptor file, not an edit here. The descriptors sit at canon/stack/runtimes in a checkout and at
stack/runtimes in an installed kit (make_kit ships them next to stack/tools); both layouts are tried, nothing else.
"""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _catalog_dir():
    """Exactly one catalog per layout (#1255 review R3): a stack layout (kit, or a lab's <C>/stack beside <C>/frostline)
    reads its own sealed stack/runtimes and never the provider checkout's canon/stack/runtimes; a checkout reads its own."""
    stack = HERE.parents[2] / 'stack'
    if (stack / 'tools').is_dir():
        return stack / 'runtimes'
    return HERE.parents[1] / 'canon/stack/runtimes'


CATALOG = _catalog_dir().resolve()


def _loader():
    """the descriptors' module, one for the whole process: a start loads this file five times, each of the modules that need its pins
    under a name of its own, and every copy read and checked all descriptors again (MEASURED: 49 ms of a start). Its catalog looks at the
    folder each time it is asked."""
    p = CATALOG / 'runtime_descriptor.py'
    held = sys.modules.get('frostline_runtime_descriptor')
    if held is not None and getattr(held, '__file__', None) == str(p):
        return held
    if not p.is_file():
        raise RuntimeError('runtime descriptors not found: %s' % p)
    spec = importlib.util.spec_from_file_location('frostline_runtime_descriptor', p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    sys.modules['frostline_runtime_descriptor'] = m
    return m


RD = _loader()
DEFAULT_BUILD = RD.load_descriptor()['runtime']['build']   # the default runtime's build
# runtime build -> (runtime version, decompressed full-manifest sha256)
MANIFESTS = RD.base_layer_manifests()
INVENTORIES = RD.base_layer_inventories()   # fingerprint -> (build, version, manifest digest)
# runtime build -> additions pins (receipt chain, trampolines relative/sha256/size); None fields: no such record
ADDITIONS = RD.additions_pins()
# runtime build -> {directory, stem, uuid, images: {install path: uuid}} of the library cache that runtime brings itself (own_cache.py)
OWN_CACHES = RD.own_caches()
digest = RD.pins_digest
LINK_VERSIONS = tuple(RD.runtime_values()[k] for k in ('link_min_version', 'link_sdk_version'))   # the default's (ui-frame-probe)


def pins_digest_of(builds):
    """What a verifier that meets records of the runtime BUILDS alone depends on: their own rows. view_cache keys a view on it (#1255 review
    R7), and a pin for another runtime leaves that key, and so the view of every machine, as it is."""
    return digest({str(b): {'manifest': MANIFESTS.get(b), 'additions': ADDITIONS.get(b)} for b in builds})


def pins_for(record):
    """The ADDITIONS row of a record's own runtime build, or None: no row, another version, or no Mac-captured receipt pins
    (a partial runtime). A relabelled record is refused by its own build's receipts (#1255 review R8)."""
    row = ADDITIONS.get(record.get('runtime_build'))
    ok = row is not None and row['runtime_version'] == record.get('runtime_version')
    return row if ok and row['source_full_manifest_sha256'] and row['source_full_receipt_sha256'] else None
