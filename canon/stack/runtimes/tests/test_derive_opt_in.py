"""ios27-r1 R1b: `frostline_derive.py --key KEY` derives an opt-in runtime's launch inputs beside the default's.

A fake kit (stack/tools with the real derive and catalog reader, stack/runtimes with the real loader, the 26.5 descriptor
and a fake opt-in 99Z99 one; no Apple bytes) and a fake runtime layer per key. Checks:
- an opt-in derive writes machine.json runtimes[key] from its own descriptor, spec (derive/runtimes/<key>) and layer, and
  leaves every top-level field (the default's) byte for byte;
- a default re-derive keeps runtimes{} entries made by this kit and drops another kit's; with none, it writes no
  runtimes key, so a 26.5-only box's machine.json has exactly main's fields;
- it refuses a partial runtime, a key the kit has no spec for, a layer that is not the key's own pin, and a box whose
  default runtime is not derived yet.
Run: python3 canon/stack/runtimes/tests/test_derive_opt_in.py"""
import hashlib
import json
import lzma
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_runtime as F   # noqa: E402

TOOLS = F.RUNTIMES.parent / 'tools'

MT = 1778107543000000000
DEFAULT, FAKE = 'ios-26.5-23F77-arm64', F.FAKE_SETUP_KEY
TREES = ('font', 'coreglyphs', 'extra-fonts', 'icu', 'textinputui', 'additions', 'additions-glass', 'additions-car', 'additions-xct')
MAIN_FIELDS = {'kind', 'kit_recipe_sha256', 'kit_version', 'runtime_base', 'generation', 'derived', 'dns_upstream', 'seconds'}


def sha(b):
    return hashlib.sha256(b).hexdigest()


def write(p, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data if isinstance(data, bytes) else data.encode())


class Kit:
    def __init__(self, test, fake_status='opt-in'):
        t = tempfile.TemporaryDirectory()
        test.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.home, self.state, self.cache = self.root / 'kit', self.root / 'state', self.root / 'cache'
        fake = F.fake(status=fake_status)
        self.pins = {DEFAULT: F.doc(F.DEFAULT_KEY)['pins']['base_layer']['inventory_sha256']}
        F.kit_tree(self.home, {F.DEFAULT_KEY: F.doc(F.DEFAULT_KEY), F.FAKE_KEY: fake})
        for name in ('frostline_derive.py', 'frostline_runtimes.py'):
            shutil.copy(TOOLS / name, self.home / 'stack/tools' / name)
        archive = b'fake mDNSResponder archive'
        write(self.cache / 'upstream/mDNSResponder-c0ffee.tar.gz', archive)
        self.recipe = {'version': '9.9.9', 'kit': {'recipe_content_sha256': 'k' * 64},
                       'runtime_base': {'inventory_sha256': None, 'runtime_version': '26.5', 'runtime_build': '23F77'},
                       'dns_upstream': {'commit': 'c0ffee', 'archive_sha256': sha(archive), 'archive_url': 'http://127.0.0.1:9/never'}}
        write(self.home / 'frostline/PROVIDER-HEAD', 'f' * 40 + '\n')
        self.recipe['runtime_base']['inventory_sha256'] = self.layer(DEFAULT)
        self.fake_pin = self.layer(FAKE)
        fake['pins']['base_layer']['inventory_sha256'] = self.fake_pin   # the opt-in descriptor pins its layer's fingerprint
        (self.home / 'stack/runtimes' / (F.FAKE_KEY + '.json')).write_text(json.dumps(fake))
        self.save_recipe()
        self.spec('derive', DEFAULT, 'infra/runtime-transfer')
        self.spec(f'derive/runtimes/{FAKE}', FAKE, f'derive/runtimes/{FAKE}/runtime-transfer', trees=('font',))

    def save_recipe(self):
        write(self.home / 'stack/core.json', json.dumps(self.recipe))

    def layer(self, key):
        """A sealed layer under CACHE/runtimes/KEY with one file; returns its inventory fingerprint."""
        layer = self.cache / 'runtimes' / key
        write(layer / 'RuntimeRoot/usr/lib/marker.txt', 'layer ' + key)
        inv = lzma.compress(json.dumps({'p': 'usr/lib/marker.txt', 'h': sha(('layer ' + key).encode())}).encode() + b'\n')
        write(layer / 'inventory.jsonl.xz', inv)
        pin = sha(b'inventory ' + key.encode())
        write(layer / 'receipt.json', json.dumps({'inventory_sha256': pin, 'inventory_xz_sha256': sha(inv), 'complete': True}))
        return pin

    def spec(self, spec, key, transfer, trees=TREES):
        """Launch-input layouts: each tree one kit receipt plus the layer file; the composed runtime; the transfer receipt."""
        marker = ('layer ' + key).encode()
        for name in trees:
            receipt = json.dumps({'tree': name, 'runtime': key}).encode()
            write(self.home / spec / name / 'files/receipt.json', receipt)
            write(self.home / spec / name / 'layout.json', json.dumps({'receipt_sha256': sha(receipt), 'entries': [
                {'p': 'receipt.json', 'k': 'f', 'm': 0o644, 't_ns': MT, 'h': sha(receipt), 'src': 'kit'},
                {'p': 'marker.txt', 'k': 'f', 'm': 0o644, 't_ns': MT, 'h': sha(marker), 'src': 'layer:usr/lib/marker.txt'}]}))
        pre = 'Contents/Resources/RuntimeRoot/'
        write(self.home / spec / 'runtime/layout.json', json.dumps({
            'header': {'runtime': key}, 'dropped': [],
            'entries': [{'path': pre + 'usr/lib/marker.txt', 'type': 'file', 'mode': 0o100644, 'mtime_ns': MT, 'size': len(marker),
                         'sha256': sha(marker), 'src': 'layer:usr/lib/marker.txt'}],
            'trailer': {'counts': {'dir': 0, 'file': 1, 'symlink': 0}, 'root': {'mode': 0o40755, 'mtime_ns': MT}, 'trailer': True}}))
        write(self.home / spec / 'runtime/receipt.template.json', json.dumps({'kind': 'template', 'runtime': key, 'tool': {'files_sha256': {}}}))
        manifest = ('transfer manifest ' + key).encode()
        write(self.home / transfer / 'manifest.jsonl', manifest)
        write(self.home / transfer / 'receipt.json', json.dumps({'runtime': key, 'manifest': {'sha256': sha(manifest)}}))

    def derive(self, *args):
        env = dict(os.environ, FROSTLINE_HOME=str(self.home), FROSTLINE_STATE=str(self.state), FROSTLINE_CACHE=str(self.cache))
        env.pop('FROSTLINE_PROVIDER_HEAD', None)
        return subprocess.run([sys.executable, '-B', '-I', str(self.home / 'stack/tools/frostline_derive.py'), *args],
                              env=env, capture_output=True, text=True, timeout=120)

    def machine(self):
        return json.loads((self.state / 'machine.json').read_text())


class DeriveOptIn(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o022))

    def ok(self, r):
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])

    def test_default_then_opt_in_then_default(self):
        kit = Kit(self)
        self.ok(kit.derive())
        first = kit.machine()
        self.assertEqual(set(first), MAIN_FIELDS)   # a 26.5-only box: main's fields, no runtimes key
        self.assertEqual(first['generation']['runtime_build'], '23F77')
        before = (kit.state / 'machine.json').read_text()

        self.ok(kit.derive('--key', FAKE))
        m = kit.machine()
        self.assertEqual({k: v for k, v in m.items() if k != 'runtimes'}, json.loads(before))   # top level untouched
        e = m['runtimes'][FAKE]
        self.assertEqual((e['generation']['runtime_version'], e['generation']['runtime_build']), (F.FAKE_VERSION, F.FAKE_BUILD))
        self.assertEqual(e['runtime_base']['inventory_sha256'], kit.fake_pin)
        self.assertEqual(e['runtime_base']['path'], str(kit.cache / 'runtimes' / FAKE))
        self.assertEqual(sorted(e['derived']), ['font', 'runtime', 'runtime-transfer'])   # the trees its spec names
        out = kit.state / 'derived/runtimes' / FAKE
        self.assertEqual(e['derived']['runtime']['path'], str(out / 'runtime'))
        self.assertEqual(json.loads((out / 'font/receipt.json').read_text())['runtime'], FAKE)
        self.assertEqual(json.loads((out / 'runtime-transfer/receipt.json').read_text())['runtime'], FAKE)
        self.assertEqual(json.loads((out / 'runtime/receipt.json').read_text())['runtime'], FAKE)
        self.assertEqual(json.loads((kit.state / 'derived/runtime/receipt.json').read_text())['runtime'], DEFAULT)

        self.ok(kit.derive('--force'))   # a default re-derive by the same kit keeps the opt-in entry
        self.assertEqual(kit.machine()['runtimes'], m['runtimes'])
        kit.recipe['kit']['recipe_content_sha256'] = 'n' * 64   # a new kit: the old opt-in derivation is not this kit's
        kit.save_recipe()
        self.ok(kit.derive())
        self.assertEqual(set(kit.machine()), MAIN_FIELDS)

    def test_the_default_key_is_the_default_path(self):
        kit = Kit(self)
        self.ok(kit.derive('--key', DEFAULT))
        self.assertEqual(set(kit.machine()), MAIN_FIELDS)

    def test_refusals(self):
        kit = Kit(self)
        r = kit.derive('--key', FAKE)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('derive the default runtime first', r.stderr)
        self.ok(kit.derive())
        layer_receipt = kit.cache / 'runtimes' / FAKE / 'receipt.json'
        good = layer_receipt.read_text()
        layer_receipt.write_text(good.replace(kit.fake_pin, kit.recipe['runtime_base']['inventory_sha256']))   # the default's pin
        r = kit.derive('--key', FAKE)
        self.assertIn('not the kit pin %s' % kit.fake_pin[:12], r.stderr)
        layer_receipt.write_text(good)
        shutil.rmtree(kit.home / 'derive/runtimes' / FAKE)
        r = kit.derive('--key', FAKE)
        self.assertIn('this kit has no launch inputs for iOS 99.0 (99Z99) arm64 (opt-in runtime)', r.stderr)
        self.assertNotIn('runtimes', kit.machine())

    def test_a_partial_runtime_is_refused(self):
        kit = Kit(self, fake_status='partial')
        self.ok(kit.derive())
        r = kit.derive('--key', FAKE)
        self.assertIn('(partial runtime)', r.stderr)
        self.assertNotIn('runtimes', kit.machine())


if __name__ == '__main__':
    unittest.main()
