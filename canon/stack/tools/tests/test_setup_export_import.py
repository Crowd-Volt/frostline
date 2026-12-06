"""canon4.24: frostline setup --export / --import on a synthetic pinned runtime (a tiny manifest, base_layer.py re-pinned to it).
Round trip, then refusals: a flipped byte, a truncated file, a foreign header, an extra trailing byte.
Run: python3 -m unittest canon/stack/tools/tests/test_setup_export_import.py   (needs zstd)"""
import argparse
import hashlib
import importlib.util
import io
import json
import lzma
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
REPO = TOOLS.parents[2]
spec = importlib.util.spec_from_file_location('frostline_setup_t', TOOLS / 'frostline_setup.py')
S = importlib.util.module_from_spec(spec)
sys.path.insert(0, str(TOOLS))
spec.loader.exec_module(S)
import frostline_ui as U   # noqa: E402

PRE = 'Contents/Resources/RuntimeRoot/'


def macho(paths):
    """a thin arm64 Mach-O header: LC_BUILD_VERSION (macOS 13.0 / sdk 14.0) + one LC_LOAD_DYLIB per path"""
    cmds = [struct.pack('<IIIIII', 0x32, 24, 1, 0xd0000, 0xe0000, 0)]
    for p in paths:
        s = p.encode() + b'\0'
        s += b'\0' * (-(24 + len(s)) % 8)
        cmds.append(struct.pack('<IIIIII', 0xc, 24 + len(s), 24, 2, 0, 0) + s)
    body = b''.join(cmds)
    return struct.pack('<IIIIIIII', 0xfeedfacf, 0x0100000c, 0, 2, len(cmds), len(body), 0, 0) + body + os.urandom(5000)


class ExportImport(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        t = Path(self.t.name)
        files = {'usr/lib/a.dylib': os.urandom(70000), 'usr/lib/big.bin': os.urandom(40 << 20), 'etc/x.txt': b'hello\n',
                 'Applications/E.app/Info.plist': b''}
        links = {'usr/lib/link.dylib': 'a.dylib'}
        dirs = ['usr', 'usr/lib', 'etc', 'Applications', 'Applications/E.app', 'empty']
        tools = {'update_dyld_sim_shared_cache': macho(['/System/Library/Frameworks/Foundation.framework/Versions/C/Foundation']),
                 'dylib-order.txt': b'/usr/lib/a.dylib\n', 'dirty-data-segments-order.txt': b'x\n'}
        rows = [json.dumps({'path': 'Contents/Resources/RuntimeRoot', 'type': 'dir', 'mode': 0o755})]
        for d in dirs:
            rows.append(json.dumps({'path': PRE + d, 'type': 'dir', 'mode': 0o755, 'mtime_ns': 1700000000000000000}))
        for p, b in files.items():
            rows.append(json.dumps({'path': PRE + p, 'type': 'file', 'mode': 0o644, 'size': len(b), 'sha256': hashlib.sha256(b).hexdigest(),
                                    'mtime_ns': 1700000000000000000}))
        for p, tg in links.items():
            rows.append(json.dumps({'path': PRE + p, 'type': 'symlink', 'mode': 0o755, 'target': tg, 'mtime_ns': 1700000000000000000}))
        for n, b in tools.items():
            rows.append(json.dumps({'path': 'Contents/Resources/' + n, 'type': 'file', 'mode': 0o755, 'size': len(b),
                                    'sha256': hashlib.sha256(b).hexdigest()}))
        raw = ('\n'.join(rows) + '\n').encode()
        setup = t / 'setupdata'
        (setup / 'manifests').mkdir(parents=True)
        (setup / 'manifests/t.jsonl.xz').write_bytes(lzma.compress(raw))
        pin = hashlib.sha256(raw).hexdigest()
        bl = (REPO / 'runtime/ui-runtime-inputs/base_layer.py').read_text()
        (t / 'base_layer.py').write_text(bl)
        # base_layer.py reads its manifest pins from runtime_pins.py beside it (the runtime descriptors); the copy gets
        # a stand-in that pins this test's manifest as the 23F77 row
        (t / 'runtime_pins.py').write_text(f'MANIFESTS = {{"23F77": ("26.5", {pin!r})}}\nINVENTORIES = {{}}\nADDITIONS = {{}}\nDEFAULT_BUILD = "23F77"\n'
                                           'def digest(table):\n    return "0" * 64\n')
        self.row = dict(S.BUILDS[S.DEFAULT_KEY], manifest='manifests/t.jsonl.xz', manifest_sha256=pin,
                        runtime_bytes=sum(map(len, files.values())), build='23F77')
        self.row['runtime_tools_sha256'] = S.tools_digest({n: {'bytes': len(b), 'sha256': hashlib.sha256(b).hexdigest()}
                                                           for n, b in tools.items()})
        self.key = 'test-key'
        self.saved = (dict(S.BUILDS), S.SETUP_DATA)
        S.BUILDS[self.key] = self.row
        S.SETUP_DATA = setup
        self.files, self.links, self.tools = files, links, tools
        self.bl = str(t / 'base_layer.py')
        # an exporter's state: the tree as setup leaves it, sealed, plus <layer>.tools
        self.a_cache = t / 'a'
        layer = self.a_cache / 'runtimes' / self.key
        root = layer / 'RuntimeRoot'
        for d in dirs:
            (root / d).mkdir(parents=True, exist_ok=True)
        for p, b in files.items():
            (root / p).write_bytes(b)
        for p, tg in links.items():
            os.symlink(tg, root / p)
        manifest = S.load_manifest_mtimes(self.row)
        S.seal_fast(layer, self.row, manifest, self.bl)
        ex = t / 'ex'
        ex.mkdir()
        for n, b in tools.items():
            (ex / n).write_bytes(b)
        digest = S.sha_file(layer / 'receipt.json')
        S.runtime_tools(self.row, ex, {}, layer, digest)
        (self.a_cache / 'runtimes' / (self.key + '.setup.json')).write_text(json.dumps({'receipt_sha256': digest}))
        self.export = t / 'state.zst'

    def tearDown(self):
        S.BUILDS.clear()
        S.BUILDS.update(self.saved[0])
        S.SETUP_DATA = self.saved[1]
        for p in Path(self.t.name).rglob('*'):
            if p.is_dir() and not p.is_symlink():
                os.chmod(p, 0o755)
        self.t.cleanup()

    def args(self, cache, **kw):
        d = dict(key=self.key, build='23F77', arch='arm64', cache_dir=str(cache), jobs=2, min_free_gb=0.0, force=False, verbose=False,
                 base_layer_module=self.bl, export_state=None, import_state=None)
        d.update(kw)
        return argparse.Namespace(**d)

    def ui(self):
        return U.UI(json_out=True, out=io.StringIO(), err=io.StringIO())

    def do_export(self):
        return S.export_state(self.args(self.a_cache, export_state=str(self.export)), self.ui())

    def do_import(self, cache):
        S.LAB2_VERIFY.clear()
        prov = S.run_import(self.args(cache, import_state=str(self.export)), self.ui())
        S.LAB2_VERIFY['thread'].join()
        return prov

    def test_round_trip(self):
        res = self.do_export()
        self.assertEqual(res['header']['builder_build_version'], {'minos': 0xd0000, 'sdk': 0xe0000})
        b = Path(self.t.name) / 'b'
        prov = self.do_import(b)
        layer = b / 'runtimes' / self.key
        self.assertEqual(prov['pipeline'], 'import')
        self.assertTrue(prov['verification']['ok'])
        m, _ = S.base_layer_module(self.bl)
        m.verify(layer, prov['receipt_sha256'], deep=True)   # lab 2's own check, every byte
        self.assertEqual((layer / 'RuntimeRoot/usr/lib/big.bin').read_bytes(), self.files['usr/lib/big.bin'])
        self.assertEqual(os.readlink(layer / 'RuntimeRoot/usr/lib/link.dylib'), 'a.dylib')
        self.assertEqual(prov['runtime_tools']['files'], json.loads(
            (self.a_cache / 'runtimes' / (self.key + '.tools') / 'receipt.json').read_text())['files'])
        self.assertNotIn('error', S.LAB2_VERIFY['box'])

    def refused(self, mutate):
        self.do_export()
        raw = bytearray(subprocess.run(['zstd', '-q', '-d', '-c', str(self.export)], capture_output=True, check=True).stdout)
        raw = mutate(raw)
        self.export.write_bytes(subprocess.run(['zstd', '-q', '-c'], input=bytes(raw), capture_output=True, check=True).stdout)
        b = Path(self.t.name) / 'b'
        with self.assertRaises(S.SetupError) as cm:
            self.do_import(b)
        self.assertFalse((b / 'runtimes' / self.key).exists(), 'nothing is published after a refusal')
        self.assertFalse((b / 'runtimes' / ('.staging-' + self.key)).exists())
        return str(cm.exception)

    def test_flipped_byte(self):
        def flip(raw):
            i = raw.index(self.files['usr/lib/a.dylib'][:64]) + 100
            raw[i] ^= 1
            return raw
        self.assertIn('does not match the pinned manifest', self.refused(flip))

    def test_flipped_tool(self):
        def flip(raw):
            i = raw.rindex(b'/usr/lib/a.dylib\n')
            raw[i] ^= 1
            return raw
        # a bad tool is not a refusal of the layer: setup records it and launches run without the shared cache
        self.do_export()
        raw = bytearray(subprocess.run(['zstd', '-q', '-d', '-c', str(self.export)], capture_output=True, check=True).stdout)
        self.export.write_bytes(subprocess.run(['zstd', '-q', '-c'], input=bytes(flip(raw)), capture_output=True, check=True).stdout)
        prov = self.do_import(Path(self.t.name) / 'c')
        self.assertIn('the runtime tools differ from the ones this kit pins', prov['runtime_tools']['error'])

    def test_truncated(self):
        self.assertIn('export', self.refused(lambda raw: raw[:len(raw) // 2]))

    def test_trailing(self):
        self.assertIn('unexpected bytes', self.refused(lambda raw: raw + b'x'))

    def test_foreign_header(self):
        def foreign(raw):
            n = struct.unpack('>Q', raw[len(S.EXPORT_MAGIC):len(S.EXPORT_MAGIC) + 8])[0]
            h0 = len(S.EXPORT_MAGIC) + 8
            h = json.loads(raw[h0:h0 + n])
            h['manifest_sha256'] = '0' * 64
            hb = json.dumps(h, sort_keys=True).encode()
            return raw[:len(S.EXPORT_MAGIC)] + struct.pack('>Q', len(hb)) + hb + raw[h0 + n:]
        self.assertIn('not this kit', self.refused(foreign))


if __name__ == '__main__':
    unittest.main()
