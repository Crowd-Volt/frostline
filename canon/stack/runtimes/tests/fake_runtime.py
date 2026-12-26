"""A fake second runtime descriptor for multi-runtime tests (ios27-r1): the 26.5 descriptor with every identity field
moved to iOS 99.0 (99Z99), so a catalog holds two complete runtimes without the 27.2 copy. No Apple bytes: the pins are
digests of fixed text."""
import copy
import hashlib
import json
from pathlib import Path

RUNTIMES = Path(__file__).resolve().parents[1]
DEFAULT_KEY, FAKE_KEY = 'ios-26.5-23F77', 'ios-99.0-99Z99'
FAKE_VERSION, FAKE_BUILD = '99.0', '99Z99'
FAKE_SETUP_KEY = FAKE_KEY + '-arm64'


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def doc(key):
    return json.loads((RUNTIMES / (key + '.json')).read_text())


def fake(default=False, status='complete', link=('16.0', '99.0')):
    """The fake descriptor; default=True makes it the catalog's default (pass the 26.5 one through not_default())."""
    d = copy.deepcopy(doc(DEFAULT_KEY))
    d['key'], d['label'] = FAKE_KEY, 'iOS 99.0 (99Z99) arm64'
    d['status'] = status
    if default:
        d['default'] = True
    else:
        d.pop('default', None)
    rt = d['runtime']
    rt.update(version=FAKE_VERSION, build=FAKE_BUILD, cache_key=FAKE_SETUP_KEY,
              dvt_identifier='com.apple.dmg.iPhoneSimulatorSDK99_0_arm64',
              volume_runtime_root=rt['volume_runtime_root'].replace('iOS 26.5', 'iOS 99.0'))
    rt['manifest'] = dict(rt['manifest'], path='manifests/%s.manifest.jsonl.xz' % FAKE_SETUP_KEY,
                          sha256=digest('fake manifest 99Z99'))
    if rt.get('archive'):
        rt['archive'] = dict(rt['archive'], sha256=digest('fake archive 99Z99'))
    if rt.get('image'):
        rt['image'] = dict(rt['image'], sha256=digest('fake image 99Z99'))
    if rt.get('apfs_layout'):
        rt['apfs_layout'] = dict(rt['apfs_layout'], path='layouts/%s.apfs-layout.xz' % FAKE_SETUP_KEY,
                                 sha256=digest('fake layout 99Z99'))
    rt['sdk'] = dict(rt['sdk'], version=FAKE_VERSION, build='99Z50', link_min_version=link[0], link_sdk_version=link[1])
    pins = d['pins']
    pins['base_layer'] = dict(pins['base_layer'], full_manifest_sha256=rt['manifest']['sha256'])
    if 'inventory_sha256' in pins['base_layer']:
        pins['base_layer']['inventory_sha256'] = digest('fake inventory 99Z99')
    add = pins['additions']
    add.update(source_full_manifest_sha256=rt['manifest']['sha256'],
               source_full_receipt_sha256=digest('fake full receipt 99Z99'),
               trampolines_receipt_sha256=digest('fake trampolines receipt 99Z99'))
    return d


def with_own_cache(d, uuid='c' * 32):
    """The descriptor of a runtime whose libraries exist only in the cache it brings itself (as 27.2's)."""
    d['dyld_cache'].update(mode='required', uuid=uuid, images={'/System/Library/Frameworks/QuartzCore.framework/QuartzCore': 'd' * 32})
    d['capabilities']['libdyld_in_prebuilt_cache_only']['value'] = True
    return d


def not_default(d):
    d = copy.deepcopy(d)
    d.pop('default', None)
    return d


def kit_tree(root, docs, runtime_files=()):
    """A kit layout under root: stack/tools (marks the layout), stack/runtimes (the real loader plus docs, key -> descriptor)
    and frostline/runtime/<relative> copied from this checkout's runtime/ for each name in runtime_files. Returns root."""
    root = Path(root)
    (root / 'stack/tools').mkdir(parents=True)
    cat = root / 'stack/runtimes'
    cat.mkdir()
    (cat / 'runtime_descriptor.py').write_bytes((RUNTIMES / 'runtime_descriptor.py').read_bytes())
    for key, d in docs.items():
        (cat / (key + '.json')).write_text(json.dumps(d))
    src = RUNTIMES.parents[2] / 'runtime'
    for rel in runtime_files:
        dest = root / 'frostline/runtime' / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((src / rel).read_bytes())
    return root
