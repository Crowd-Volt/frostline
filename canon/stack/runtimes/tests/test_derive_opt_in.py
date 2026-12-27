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
import fcntl
import hashlib
import json
import lzma
import os
import plistlib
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
# fingerprint() of a plain default derive of this fake kit by main's derive (before R1b, ccce66c815; the value anew since the commit has its 40 letters)
MAIN_DEFAULT = '684abc2e184ab47449b3612cec0913ae9e12172df111392fcd02699b33712924'
MAIN_FIELDS = {'kind', 'kit_recipe_sha256', 'kit_version', 'runtime_base', 'generation', 'derived', 'dns_upstream', 'seconds'}


def sha(b):
    return hashlib.sha256(b).hexdigest()


def write(p, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data if isinstance(data, bytes) else data.encode())


def fingerprint(kit):
    """A default derive's output without this run's own facts: seconds, the temp root, the runtime receipt that embeds it."""
    m = json.loads((kit.state / 'machine.json').read_text().replace(str(kit.root), 'ROOT'))
    m.pop('seconds')
    m['derived']['runtime'].pop('receipt_sha256')
    files = []
    for p in sorted((kit.state / 'derived').rglob('*')):
        rel = str(p.relative_to(kit.state))
        if p.name == '.derive.lock' or rel == 'derived/runtime/receipt.json':
            continue
        body = os.readlink(p) if p.is_symlink() else sha(p.read_bytes().replace(str(kit.root).encode(), b'ROOT')) if p.is_file() else ''
        files.append([rel, oct(p.lstat().st_mode), body.replace(str(kit.root), 'ROOT')])
    return sha(json.dumps([m, files], sort_keys=True).encode())


class Kit:
    def __init__(self, test, fake_status='opt-in', fake_trees=('font', 'additions-xct'), fake_folder=FAKE):
        t = tempfile.TemporaryDirectory()
        test.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.home, self.state, self.cache = self.root / 'kit', self.root / 'state', self.root / 'cache'
        fake = F.fake(status=fake_status)
        if fake_folder != FAKE:
            F.with_own_cache(fake)
        self.pins = {DEFAULT: F.doc(F.DEFAULT_KEY)['pins']['base_layer']['inventory_sha256']}
        F.kit_tree(self.home, {F.DEFAULT_KEY: F.doc(F.DEFAULT_KEY), F.FAKE_KEY: fake})
        for name in ('frostline_derive.py', 'frostline_runtimes.py'):
            shutil.copy(TOOLS / name, self.home / 'stack/tools' / name)
        archive, commit = b'fake mDNSResponder archive', 'c0ffee' + '0' * 34
        write(self.cache / f'upstream/mDNSResponder-{commit}.tar.gz', archive)
        self.recipe = {'version': '9.9.9', 'kit': {'recipe_content_sha256': 'k' * 64},
                       'runtime_base': {'inventory_sha256': None, 'runtime_version': '26.5', 'runtime_build': '23F77'},
                       'dns_upstream': {'commit': commit, 'archive_sha256': sha(archive), 'archive_url': 'http://127.0.0.1:9/never'}}
        write(self.home / 'frostline/PROVIDER-HEAD', 'f' * 40 + '\n')
        self.recipe['runtime_base']['inventory_sha256'] = self.layer(DEFAULT)
        self.fake_pin = self.layer(FAKE, fake_folder)
        fake['pins']['base_layer']['inventory_sha256'] = self.fake_pin   # the opt-in descriptor pins its layer's fingerprint
        (self.home / 'stack/runtimes' / (F.FAKE_KEY + '.json')).write_text(json.dumps(fake))
        self.save_recipe()
        self.spec('derive', DEFAULT, 'infra/runtime-transfer')
        self.spec(f'derive/runtimes/{FAKE}', FAKE, f'derive/runtimes/{FAKE}/runtime-transfer', trees=fake_trees)

    def save_recipe(self):
        write(self.home / 'stack/core.json', json.dumps(self.recipe))

    def layer(self, key, folder=None):
        """A sealed layer under CACHE/runtimes/KEY (or folder) with one file; returns its inventory fingerprint."""
        layer = self.cache / 'runtimes' / (folder or key)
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
        self.assertEqual(sorted(e['derived']), ['font', 'runtime', 'runtime-transfer'])   # its spec's trees (xct needs an Xcode)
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

    def test_an_opt_in_whose_libraries_are_in_apples_cache_is_read_in_apples_folders(self):
        folder = FAKE + '.simruntime/Contents/Resources'
        kit = Kit(self, fake_folder=folder)
        # a kit file with a runtime file's hash taken out (the import-only kit): derive puts it back from the layer's inventory
        rel = f'derive/runtimes/{FAKE}/font/layout.json'
        whole = (kit.home / rel).read_bytes()
        marker = sha(('layer ' + FAKE).encode()).encode()
        self.assertIn(marker, whole)
        (kit.home / rel).write_bytes(whole.replace(marker, b'@L0@'))
        write(kit.home / 'derive/runtimes' / FAKE / 'TOKENS.json', json.dumps({'files': {rel: {'sha256': sha(whole)}}}))
        self.ok(kit.derive())
        self.ok(kit.derive('--key', FAKE))
        e = kit.machine()['runtimes'][FAKE]
        self.assertEqual(e['runtime_base']['path'], str(kit.cache / 'runtimes' / folder))
        self.assertEqual((kit.state / 'derived/runtimes' / FAKE / 'font/marker.txt').read_text(), 'layer ' + FAKE)

    def test_the_default_path_is_mains(self):   # value for value, not field names only
        kit = Kit(self)
        self.ok(kit.derive())
        self.assertEqual(fingerprint(kit), MAIN_DEFAULT)

    def test_a_default_tree_missing_from_the_kit_fails(self):   # FU-6: only an opt-in spec may leave a tree out
        kit = Kit(self)
        (kit.home / 'derive/icu/layout.json').unlink()
        r = kit.derive()
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((kit.state / 'machine.json').exists())

    def test_the_dns_source_is_named_by_a_commit(self):   # its name is part of a file's: no path of its own
        for name in ('../../../elsewhere', '', 'c0ffee', 'g' * 40):
            kit = Kit(self)
            kit.recipe['dns_upstream']['commit'] = name
            kit.save_recipe()
            r = kit.derive()
            self.assertNotEqual(r.returncode, 0, name)
            self.assertIn('the DNS-SD source names no commit', r.stderr, name)

    def test_no_key_names_the_default_runtime(self):   # FU-1: '', the setup key and the descriptor key of the default
        kit = Kit(self)
        self.ok(kit.derive())
        before = (kit.state / 'machine.json').read_text()
        for key in ('', DEFAULT, F.DEFAULT_KEY):
            r = kit.derive('--key', key)
            self.assertIn("derive: --key names an opt-in runtime; the kit's default runtime derives with no --key", r.stderr, key)
        for key in ('..', '../x', 'ios-27.9-NOPE-arm64'):   # a clean refusal, not a traceback
            r = kit.derive('--key', key)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn('derive: --key %s:' % key, r.stderr)
            self.assertNotIn('Traceback', r.stderr)
        self.assertEqual((kit.state / 'machine.json').read_text(), before)
        self.assertFalse((kit.state / 'derived/runtimes').exists())

    def test_one_derive_at_a_time(self):   # FU-3: a derive waits for the one holding the lock, then writes its own temp file
        kit = Kit(self)
        self.ok(kit.derive())
        with (kit.state / 'derived/.derive.lock').open('a') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            env = dict(os.environ, FROSTLINE_HOME=str(kit.home), FROSTLINE_STATE=str(kit.state), FROSTLINE_CACHE=str(kit.cache))
            p = subprocess.Popen([sys.executable, '-B', '-I', str(kit.home / 'stack/tools/frostline_derive.py'), '--key', FAKE],
                                 env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            with self.assertRaises(subprocess.TimeoutExpired):
                p.wait(timeout=3)
            self.assertNotIn('runtimes', kit.machine())
        out, err = p.communicate(timeout=120)
        self.assertEqual(p.returncode, 0, err[-2000:])
        self.assertIn(FAKE, kit.machine()['runtimes'])
        self.assertEqual([x.name for x in kit.state.glob('.machine.json*')], [])

    def test_an_opt_in_keeps_its_own_xctest_tree(self):   # FU-5: its own earlier tree; the default's Xcode stamp is not its
        kit = Kit(self)
        self.ok(kit.derive())
        self.ok(kit.derive('--key', FAKE))
        self.assertNotIn('additions-xct', kit.machine()['runtimes'][FAKE]['derived'])   # no Xcode given: not built
        xct = kit.state / 'derived/runtimes' / FAKE / 'additions-xct'
        write(xct / 'receipt.json', json.dumps({'tree': 'additions-xct', 'runtime': FAKE}).encode())   # the kit's pinned tree
        self.ok(kit.derive('--key', FAKE))
        e = kit.machine()['runtimes'][FAKE]['derived']['additions-xct']
        self.assertNotIn('xctest', e)   # the default's pinned Xcode 26.6 is not this runtime's
        write(xct / 'receipt.json', b'a tree made from the user\'s Xcode')
        m = kit.machine()
        own = {'path': str(xct), 'receipt_sha256': sha(b"a tree made from the user's Xcode"),
               'xctest': {'form': 'derived', 'version': '27.2', 'build': '24C1'}}
        m['runtimes'][FAKE]['derived']['additions-xct'] = own
        (kit.state / 'machine.json').write_text(json.dumps(m))
        self.ok(kit.derive('--key', FAKE))
        self.assertEqual(kit.machine()['runtimes'][FAKE]['derived']['additions-xct'], own)

    def test_an_update_renews_our_files_beside_the_persons_xctest(self):
        """the tree for UI tests has the person's Xcode files and ours. An update sees no Xcode; it kept the whole tree, so a UI test went on
        with the drawing library of the kit that first saw the Xcode while `up` had the new one (MEASURED 12-27: seven weeks old)."""
        kit, ours = Kit(self), 'usr/lib/libDrawing.dylib'
        theirs = {'Library/Frameworks/XCTest.framework/XCTest': 0o755, 'Library/PrivateFrameworks/XCTestCore.framework/XCTestCore': 0o755,
                  'Library/Xcode/Agents/xctest': 0o755, 'usr/lib/libXCTestBundleInject.dylib': 0o644}
        xcode = kit.root / 'Developer'
        for rel, mode in theirs.items():
            write(xcode / rel, 'of the person: ' + rel)
            (xcode / rel).chmod(mode)
        write(xcode / 'Library/Frameworks/XCTest.framework/Info.plist',
              plistlib.dumps({'CFBundleShortVersionString': '27.3', 'DTXcodeBuild': '27C43', 'DTXcode': '2730'}))

        def release(drawing, name):
            """the kit becomes the release NAME, its drawing library DRAWING"""
            row = {'relative': ours, 'sha256': sha(drawing), 'size': len(drawing)}
            for tree in ('additions-car', 'additions-xct'):
                receipt = json.dumps({'tree': tree, 'resources': [row]}).encode()
                write(kit.home / 'derive' / tree / 'files/receipt.json', receipt)
                write(kit.home / 'derive' / tree / 'files/resources' / ours, drawing)
                write(kit.home / 'derive' / tree / 'layout.json', json.dumps({'receipt_sha256': sha(receipt), 'entries': [
                    {'p': 'receipt.json', 'k': 'f', 'm': 0o644, 't_ns': MT, 'h': sha(receipt), 'src': 'kit'},
                    {'p': 'resources/' + ours, 'k': 'f', 'm': 0o555, 't_ns': MT, 'h': sha(drawing), 'src': 'kit'}]}))
            kit.recipe['kit']['recipe_content_sha256'] = name * 64
            kit.save_recipe()

        tree = kit.state / 'derived/additions-xct'
        persons = lambda: {rel: ((tree / 'resources/Developer' / rel).read_text(), bool((tree / 'resources/Developer' / rel).stat().st_mode & 0o111))   # noqa: E731
                           for rel in theirs}
        release(b'drawing of March', 'a')
        self.ok(kit.derive('--xctest-platform', str(xcode)))
        first, given = kit.machine()['derived']['additions-xct'], persons()
        self.assertEqual(given, {rel: ('of the person: ' + rel, mode == 0o755) for rel, mode in theirs.items()})
        shutil.rmtree(xcode)   # the person's Mac is far away

        release(b'drawing of May', 'b')
        self.ok(kit.derive())
        second = kit.machine()['derived']['additions-xct']
        self.assertEqual((tree / 'resources' / ours).read_bytes(), b'drawing of May')
        self.assertEqual(persons(), given)
        self.assertEqual((second['xctest'], second['receipt_sha256']), (first['xctest'], sha((tree / 'receipt.json').read_bytes())))
        listed = {r['relative']: r['sha256'] for r in json.loads((tree / 'receipt.json').read_text())['resources']}
        self.assertEqual(listed, {str(p.relative_to(tree / 'resources')): sha(p.read_bytes()) for p in (tree / 'resources').rglob('*') if p.is_file()})

        was = tree.stat().st_ino
        self.ok(kit.derive())   # the same kit again (a second account, `setup`): nothing is built
        self.assertEqual((tree.stat().st_ino, kit.machine()['derived']['additions-xct']), (was, second))

        m = kit.machine()   # an update that ended before it wrote its row: the tree is whole by its own receipt
        m['derived']['additions-xct'] = first
        (kit.state / 'machine.json').write_text(json.dumps(m))
        release(b'drawing of July', 'c')
        self.ok(kit.derive())
        self.assertEqual((tree / 'resources' / ours).read_bytes(), b'drawing of July')
        self.assertEqual(persons(), given)

        spoiled = tree / 'resources/Developer/Library/Xcode/Agents/xctest'   # a file that changed since is not taken for the person's
        spoiled.chmod(0o755)
        spoiled.write_text('something else')
        third = kit.machine()['derived']['additions-xct']
        release(b'drawing of September', 'd')
        self.ok(kit.derive())
        self.assertEqual(kit.machine()['derived']['additions-xct'], third)   # as it was: the launch's own check names the file
        self.assertEqual((tree / 'resources' / ours).read_bytes(), b'drawing of July')
        self.assertEqual([p.name for p in tree.parent.iterdir() if p.name.startswith('.additions-xct')], [])

    def test_refusals(self):
        kit = Kit(self)
        r = kit.derive('--key', FAKE)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('derive the default runtime first', r.stderr)
        self.ok(kit.derive())
        kit.recipe['kit']['recipe_content_sha256'] = 'n' * 64   # FU-1: the default was derived by another kit
        kit.save_recipe()
        self.assertIn('derive the default runtime first', kit.derive('--key', FAKE).stderr)
        kit.recipe['kit']['recipe_content_sha256'] = 'k' * 64
        kit.save_recipe()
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

    @unittest.skipIf(os.geteuid() == 0, 'root writes any folder')
    def test_an_installed_account_is_told_the_installers_command(self):   # ios27 R1c e2e (lab 14): it was a PermissionError traceback
        kit = Kit(self)
        self.ok(kit.derive())
        derived = kit.state / 'derived'
        derived.chmod(0o555)   # the shared store, as an installed account sees it
        self.addCleanup(derived.chmod, 0o755)
        r = kit.derive('--key', FAKE)
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn('Traceback', r.stderr)
        self.assertIn(f'only root writes: sudo bash {kit.home}/install/install.sh --runtime {FAKE}\n', r.stderr)
        self.assertFalse((derived / 'runtimes').exists())
        self.assertIn('install/install.sh --yes', kit.derive().stderr)   # the default's is still the installer's

    def test_a_partial_runtime_is_refused(self):
        kit = Kit(self, fake_status='partial')
        self.ok(kit.derive())
        r = kit.derive('--key', FAKE)
        self.assertIn('(partial runtime)', r.stderr)
        self.assertNotIn('runtimes', kit.machine())


if __name__ == '__main__':
    unittest.main()
