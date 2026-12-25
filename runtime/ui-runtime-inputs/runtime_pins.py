"""Runtime pins for the ui-runtime-inputs modules, read from the runtime descriptors (iOS-version-as-data).

base_layer.py, additions.py, resource_view.py and textinputui.py used to hold the iOS 26.5 (23F77) values as
constants. They now read one table per runtime build from the descriptors (canon/stack/runtimes/<key>.json), so a
new runtime is a descriptor file, not an edit here. The descriptors sit at canon/stack/runtimes in a checkout and at
stack/runtimes in an installed kit (make_kit ships them next to stack/tools); both layouts are tried, nothing else.
"""
import importlib.util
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
    p = CATALOG / 'runtime_descriptor.py'
    if not p.is_file():
        raise RuntimeError('runtime descriptors not found: %s' % p)
    spec = importlib.util.spec_from_file_location('frostline_runtime_descriptor', p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


RD = _loader()
DEFAULT_BUILD = RD.load_descriptor()['runtime']['build']   # the default runtime's build
# runtime build -> (runtime version, decompressed full-manifest sha256)
MANIFESTS = RD.base_layer_manifests()
INVENTORIES = RD.base_layer_inventories()   # fingerprint -> (build, version, manifest digest)
# runtime build -> additions pins (receipt chain, trampolines relative/sha256/size); None fields: no such record
ADDITIONS = RD.additions_pins()
# runtime build -> {flag file below the runtime root: {flag: on}}; only the builds that need a flag other than their own file has it
FEATURE_FLAGS = RD.feature_flags()
digest = RD.pins_digest
LINK_VERSIONS = tuple(RD.runtime_values()[k] for k in ('link_min_version', 'link_sdk_version'))   # the default's (ui-frame-probe)
# everything a verifier reading these pins depends on; view_cache and base_layer_cache key on it (#1255 review R6/R7)
PINS_DIGEST = digest({'default_build': DEFAULT_BUILD, 'manifests': MANIFESTS, 'additions': ADDITIONS,
                      **({'feature_flags': FEATURE_FLAGS} if FEATURE_FLAGS else {})})


def pins_for(record):
    """The ADDITIONS row of a record's own runtime build, or None: no row, another version, or no Mac-captured receipt pins
    (a partial runtime). A relabelled record is refused by its own build's receipts (#1255 review R8)."""
    row = ADDITIONS.get(record.get('runtime_build'))
    ok = row is not None and row['runtime_version'] == record.get('runtime_version')
    return row if ok and row['source_full_manifest_sha256'] and row['source_full_receipt_sha256'] else None
